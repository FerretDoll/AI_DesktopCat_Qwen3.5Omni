"""Validation and aggregation for the device relay's limited data contract."""

import hashlib
import json
import os
import re
import stat
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from .education_cards import curriculum_reference


TOKEN = re.compile(r'[A-Za-z0-9_-]{43}')
ID = re.compile(r'[a-f0-9]{32}')
ALIAS = re.compile(r'[a-f0-9]{20}')
HASH = re.compile(r'[a-f0-9]{64}')
MAX_ROWS = 30_000
MAX_MATERIAL_ROWS = 5_000
HISTORY_DAYS = 93
RECOVERY_HEADER = 'X-DesktopCat-Recovery'
INCIDENT_CHECK_HEADER = 'X-DesktopCat-Incident-Check'
ALIAS_KEY_HEADER = 'X-DesktopCat-Alias-Key'


def object_only(value):
    if not isinstance(value, dict):
        raise ValueError('请求必须是 JSON 对象')
    return value


def read_device_credentials(path):
    with Path(path).expanduser().open('rb') as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or (os.name == 'posix'
                and (info.st_uid != os.geteuid() or info.st_mode & 0o077)):
            raise ValueError('设备凭据文件必须仅允许当前用户访问')
        data = object_only(json.loads(source.read(2048)))
    identifier, token = data.get('device_id'), data.get('token')
    alias_key = data.get('alias_key')
    if (not isinstance(identifier, str) or not ID.fullmatch(identifier)
            or not isinstance(token, str) or not TOKEN.fullmatch(token)
            or ('alias_key' in data and (not isinstance(alias_key, str) or not TOKEN.fullmatch(alias_key)))):
        raise ValueError('设备凭据格式有误')
    return identifier, token, alias_key


def counter(value, *, maximum=2_147_483_647):
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError('统计或版本字段无效')
    return value


def checked_incident(value, locked):
    if value is None and not locked:
        return None
    data = object_only(value)
    if set(data) != {'id', 'opened', 'closed'} or not isinstance(data['id'], str) or not ID.fullmatch(data['id']):
        raise ValueError('接管事件格式无效')
    opened = counter(data['opened'], maximum=4_102_444_800)
    closed = data['closed']
    if (not opened or (closed is None) != locked
            or closed is not None and counter(closed, maximum=4_102_444_800) < opened):
        raise ValueError('接管事件和设备状态不一致')
    return data


def missing_open_incident(local, active):
    """Use the relay's pending incident if the device has no matching or later record."""
    return local is None or (local['id'] != active['id'] and local['opened'] <= active['opened'])


def iso_day(value):
    if not isinstance(value, str):
        raise ValueError('请选择日期')
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError('请选择有效的日期')
    return parsed


def https_origin(value):
    url = urlsplit(value)
    if (url.scheme != 'https' or not url.hostname or url.username is not None or url.password is not None
            or url.query or url.fragment or url.path not in ('', '/') or '\\' in value or not value.isprintable()
            or any(char.isspace() for char in value)):
        raise ValueError('同步地址必须是 HTTPS 站点根地址')
    # Access the property to validate any port as well.
    if url.port == 0:
        raise ValueError('同步端口无效')
    return url.geturl().rstrip('/')


def canonical(value):
    return json.dumps(value, ensure_ascii=True, separators=(',', ':'), sort_keys=True)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def alias_key_proof(key):
    return digest('desktopcat-alias-key:' + key)


def checked_snapshot(value, today):
    data = object_only(value)
    if not {'profiles', 'daily'} <= data.keys() or data.keys() - {'profiles', 'daily', 'materials'}:
        raise ValueError('同步快照只能包含档案代号、作答和练习完成统计')
    profiles, rows = data['profiles'], data['daily']
    if not isinstance(profiles, dict) or len(profiles) > 500 or not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise ValueError('同步快照超出容量')
    if not all(isinstance(key, str) and ALIAS.fullmatch(key) and isinstance(group, str)
               and (not group or ALIAS.fullmatch(group)) for key, group in profiles.items()):
        raise ValueError('同步档案代号无效')
    seen = set()
    for row in rows:
        if not isinstance(row, list) or len(row) != 7:
            raise ValueError('每日统计条目无效')
        who, day, skill, completed, correct, hints, unclear = row
        if (not isinstance(who, str) or who not in profiles or not isinstance(skill, str)
                or curriculum_reference(skill) is None):
            raise ValueError('每日统计的档案或知识点无效')
        day = iso_day(day)
        if not 0 <= (today - day).days < HISTORY_DAYS:
            raise ValueError('每日统计超出同步范围')
        key = (who, day, skill)
        if key in seen:
            raise ValueError('每日统计条目重复')
        seen.add(key)
        if not 0 < counter(completed) or counter(correct) > completed:
            raise ValueError('首次答对数或完成次数无效')
        counter(hints)
        counter(unclear)
    if 'materials' in data:
        material_rows = data['materials']
        if not isinstance(material_rows, list) or len(material_rows) > MAX_MATERIAL_ROWS:
            raise ValueError('绘本与笔画统计超出容量')
        seen_materials = set()
        for row in material_rows:
            if not isinstance(row, list) or len(row) != 4:
                raise ValueError('绘本与笔画统计条目无效')
            who, raw_day, book, stroke = row
            if not isinstance(who, str) or who not in profiles:
                raise ValueError('绘本与笔画统计的档案无效')
            day = iso_day(raw_day)
            key = (who, day)
            if key in seen_materials or not 0 <= (today - day).days < HISTORY_DAYS:
                raise ValueError('绘本与笔画统计重复或超出同步范围')
            if not (counter(book, maximum=1000) + counter(stroke, maximum=1000)):
                raise ValueError('绘本与笔画完成数无效')
            seen_materials.add(key)
    return data


def report_window(period, selected):
    chosen = iso_day(selected + '-01' if isinstance(selected, str) and period == 'month' else selected)
    try:
        if period == 'week':
            start = chosen - timedelta(days=chosen.weekday())
            end = start + timedelta(days=7)
        elif period == 'month':
            start = chosen
            end = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        else:
            raise ValueError('请选择周报或月报')
    except OverflowError:
        raise ValueError('报告周期超出支持范围') from None
    return start.isoformat(), end.isoformat()


def report_coverage(report, sources):
    """Describe coverage within the selected window, even for devices with zero events."""
    sources = tuple(sources)
    devices = len(sources)
    latest = max((day for day, _ in sources if day), default=None)
    available = complete = 0
    if latest:
        start = iso_day(report['start']).toordinal()
        end = min(iso_day(report['end']).toordinal() - 1, iso_day(latest).toordinal())
        if start <= end:
            for day, scope_complete in sources:
                if not day:
                    continue
                last = iso_day(day).toordinal()
                first = last - HISTORY_DAYS + 1
                available += first <= end and start <= last
                complete += scope_complete and first <= start and end <= last
    if not devices:
        notice = '此报告范围暂无关联设备。'
    elif not available:
        notice = f'所选周期暂无可用的同步统计（0/{devices} 台设备）。'
        if latest:
            notice += f'最新同步日期为 {latest}。'
    else:
        cutoff = date.fromordinal(end).isoformat()
        notice = f'截至 {cutoff}，所选周期收到 {available}/{devices} 台设备的统计，其中 {complete} 台覆盖完整。'
        if complete < devices:
            notice += '汇总仅包含已收到的记录。'
    return dict(devices=devices, available=available, complete=complete, latest=latest, notice=notice)


def summarize_materials(roster, rows, start, end, *, partial=False):
    learners = {key: Counter() for key in roster}
    for key, day, book, stroke in rows:
        if key in learners and start <= day < end:
            learners[key].update(book=book, stroke=stroke)
    return dict(learners=[dict(label=key, book=value['book'], stroke=value['stroke'])
                          for key, value in sorted(learners.items())],
                participated=sum(bool(value['book'] or value['stroke']) for value in learners.values()),
                book=sum(value['book'] for value in learners.values()),
                stroke=sum(value['stroke'] for value in learners.values()), partial=partial)


def summarize(snapshot, period, selected, *, group=None):
    start, end = report_window(period, selected)
    roster = {key: value for key, value in snapshot['profiles'].items() if group is None or value == group}
    learners = {key: Counter() for key in roster}
    skills = {}
    for key, day, skill, *counts in snapshot['daily']:
        if key in roster and start <= day < end:
            stats = dict(zip(('completed', 'correct', 'hints', 'unclear'), counts))
            learners[key].update(stats)
            skills.setdefault(skill, Counter()).update(stats)

    def rows(values):
        return [dict(label=key, completed=value['completed'], correct=value['correct'], hints=value['hints'],
                     unclear=value['unclear']) for key, value in sorted(values.items())]

    result = dict(start=start, end=end, learners=rows(learners), skills=rows(skills),
                  groups=sorted(set(snapshot['profiles'].values()) - {''}),
                  participated=sum(item['completed'] > 0 for item in learners.values()),
                  completed=sum(item['completed'] for item in learners.values()))
    if 'materials' in snapshot:
        result['materials'] = summarize_materials(roster, snapshot['materials'], start, end)
    return result
