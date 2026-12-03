const {connection} = require('../../services/remote');

function today() {
  const now = new Date();
  const pad = value => String(value).padStart(2, '0');
  return now.getFullYear() + '-' + pad(now.getMonth() + 1) + '-' + pad(now.getDate());
}

function deviceStatus(state, safety) {
  return (state.online ? '设备在线' : '设备离线') +
    (state.day ? ' · ' + state.day + ' 已用 ' + Math.floor(state.seconds / 60) + ' 分钟' : ' · 尚未收到设备状态') +
    (state.locked && !safety ? ' · 已暂停互动，请在设备本机验证' : '');
}

function familyStatus(devices, children) {
  return `${children} 位儿童 · ${devices.length} 台设备 · ${devices.filter(item => item.online).length} 台在线`;
}

Page({
  data: {
    localDebug: false,
    origin: '', token: '', busy: false, message: '', connected: false, guardian: false, cohort: false, family: false,
    label: '', status: '', policyStatus: '', policyConflict: '', minutes: '0', words: '',
    period: 0, date: today(), groupIndex: 0, groups: ['全部班级'], report: null, reportPDFReady: false, reportMessage: '',
    householdDevices: [], householdChildren: [], manageChildren: [], deviceIndex: 0, childIndex: 0, managedChildIndex: 0,
    deviceLabel: '', deviceKey: '', childName: '', renameName: '', profileIndex: 0, profileChoices: [], linkStatus: '', linked: false,
    safetyReady: false, safetySummary: '', safetyAlerts: [],
  },
  onLoad() {
    this.setData({localDebug: wx.getDeviceInfo?.().platform === 'devtools'});
  },
  openLocalDebug() {
    if (this.data.localDebug) wx.navigateTo({url: '/pages/connect/index'});
  },
  onShow() {
    this.pauseSafety();
    this.pollSafety();
    this.safetyTimer = setInterval(() => this.pollSafety(), 10000);
  },
  onHide() { this.pauseSafety(); },
  onUnload() { this.pauseSafety(); },
  pauseSafety() {
    clearInterval(this.safetyTimer);
    this.safetyTicket = (this.safetyTicket || 0) + 1;
    this.safetyPolling = null;
  },
  pollSafety() { if (!this.data.busy) void this.refreshSafety(); },
  updateOrigin(event) { this.setData({origin: event.detail.value}); },
  updateToken(event) { this.setData({token: event.detail.value}); },
  updateMinutes(event) { this.dirty = true; this.setData({minutes: event.detail.value}); },
  updateWords(event) { this.dirty = true; this.setData({words: event.detail.value}); },
  clearReport(selection = {}) {
    this.reportQuery = '';
    this.setData({...selection, report: null, reportPDFReady: false, reportMessage: '请选择「查看报告」读取当前筛选。'});
  },
  updatePeriod(event) {
    if (this.data.busy) return;
    const period = Number(event.detail.value);
    const date = period ? this.data.date.slice(0, 7) : this.data.date.length === 7 ? this.data.date + '-01' : this.data.date;
    this.clearReport({period, date});
  },
  updateDate(event) {
    if (!this.data.busy) this.clearReport({date: event.detail.value});
  },
  updateGroup(event) {
    if (!this.data.busy) this.clearReport({groupIndex: Number(event.detail.value)});
  },
  updateDevice(event) {
    if (this.data.busy) return;
    this.dirty = false;
    this.showPolicy(null);
    this.clearReport({deviceIndex: Number(event.detail.value), profileIndex: 0});
    this.showLinks();
    return this.refresh();
  },
  updateChild(event) {
    if (this.data.busy) return;
    this.clearReport({childIndex: Number(event.detail.value)});
    return this.refresh();
  },
  updateManagedChild(event) {
    if (this.data.busy) return;
    const managedChildIndex = Number(event.detail.value);
    this.setData({managedChildIndex, renameName: managedChildIndex ? this.data.manageChildren[managedChildIndex].label : '',
      profileIndex: 0});
    this.showLinks();
  },
  updateDeviceKey(event) { this.setData({deviceKey: event.detail.value}); },
  updateChildName(event) { this.setData({childName: event.detail.value}); },
  updateRenameName(event) { this.setData({renameName: event.detail.value}); },
  updateProfileIndex(event) { this.setData({profileIndex: Number(event.detail.value)}); },

  clearConnection() {
    this.request = null;
    this.dirty = false;
    this.revision = null;
    this.policyDevice = '';
    this.policyBase = this.policyConflict = null;
    this.reportQuery = '';
    this.safetyTicket = (this.safetyTicket || 0) + 1;
    this.showSafety();
    this.setData({connected: false, guardian: false, cohort: false, family: false, label: '', status: '',
      policyStatus: '', policyConflict: '', token: '',
      minutes: '0', words: '', groupIndex: 0, groups: ['全部班级'], report: null, reportPDFReady: false, reportMessage: '',
      householdDevices: [], householdChildren: [], manageChildren: [],
      deviceIndex: 0, childIndex: 0, managedChildIndex: 0, deviceLabel: '', deviceKey: '', childName: '', renameName: '',
      profileIndex: 0, profileChoices: [], linkStatus: '', linked: false});
  },
  disconnect() {
    this.clearConnection();
    this.setData({message: '已退出。'});
  },
  async run(action) {
    if (this.data.busy) return;
    this.safetyTicket = (this.safetyTicket || 0) + 1;
    this.safetyPolling = null;
    this.setData({busy: true, message: ''});
    try { await action(); }
    catch (error) {
      if (error.status === 401) this.clearConnection();
      this.setData({message: error.message});
    } finally { this.setData({busy: false}); }
  },
  signIn() {
    return this.run(async () => {
      const token = this.data.token;
      this.setData({token: ''});
      this.request = connection(this.data.origin, token);
      await this.load(true);
    });
  },
  refresh() { return this.run(() => this.load()); },
  showSafety(devices) {
    this.safetyDevices = devices;
    if (!Array.isArray(devices)) {
      this.setData({safetyReady: false, safetySummary: '', safetyAlerts: []});
      return;
    }
    const alerts = devices.filter(item => item.locked || (item.incident && !item.incident.seen)).map(item => {
      const event = item.incident;
      return {
        id: item.id, label: item.label, incident: event?.id || '', canSee: !!event && !event.seen,
        state: (item.online ? '' : '设备离线 · ') + (item.locked
          ? '互动已暂停，请在设备本机验证后继续。' : '最近同步时，设备互动已恢复。'),
        notice: event ? `触发于 ${new Date(event.opened * 1000).toLocaleString()}${event.seen ? ' · 家长已查看' : ''}` : '',
      };
    });
    const offline = devices.filter(item => !item.online).length;
    const summary = (alerts.length ? `${alerts.length} 台设备有接管提醒。` : '暂无待处理的接管提醒。')
      + (offline ? ` ${offline} 台设备离线或尚未同步。` : '');
    this.setData({safetyReady: true, safetySummary: summary, safetyAlerts: alerts});
  },
  async refreshSafety() {
    if (!this.request || !this.safetyDevices || this.safetyPolling) return;
    const ticket = this.safetyTicket = (this.safetyTicket || 0) + 1;
    this.safetyPolling = ticket;
    try {
      const selected = this.data.family ? this.data.householdDevices[this.data.deviceIndex]?.id : '';
      const data = await this.request('/safety' + (selected ? '?device=' + encodeURIComponent(selected) : ''));
      if (ticket !== this.safetyTicket) return;
      this.showSafety(data.devices);
      if (this.data.family) {
        const current = this.data.householdDevices.filter(device => device.id);
        const ids = new Set(data.devices.map(device => device.id));
        if (ids.size !== current.length || current.some(device => !ids.has(device.id))) {
          await this.refresh();
          return;
        }
        this.setData({status: familyStatus(data.devices, Math.max(0, this.data.householdChildren.length - 1))});
        if (data.device && selected) this.showPolicy(data.device, false, selected);
      } else if (data.device) {
        this.setData({status: deviceStatus(data.device, data.devices)});
        if (data.device.role === 'guardian') this.showPolicy(data.device);
      }
    } catch (error) {
      if (ticket !== this.safetyTicket) return;
      if (error.status === 401) {
        this.clearConnection();
        this.setData({message: error.message});
      } else {
        this.setData({safetySummary: '暂时无法更新，以下为上次读取的状态。'});
      }
    } finally {
      if (this.safetyPolling === ticket) this.safetyPolling = null;
    }
  },
  markSafetySeen(event) {
    const {device, incident} = event.currentTarget.dataset;
    return this.run(async () => {
      const ticket = this.safetyTicket = (this.safetyTicket || 0) + 1;
      try {
        const updated = await this.request('/safety', {device, incident});
        if (ticket === this.safetyTicket) this.showSafety(this.safetyDevices.map(item => item.id === updated.id ? updated : item));
      } catch (error) {
        if (error.status === 409) await this.refreshSafety();
        throw error;
      }
    });
  },
  showPolicy(state, resetPolicy, device = '') {
    this.policyDevice = state ? device : '';
    const policyStatus = !state ? '' : state.pending ? '等待设备确认'
      : state.last_seen ? '设备已确认当前设置' : '等待设备首次同步';
    const patch = {guardian: !!state, deviceLabel: state && device ? state.label : '',
      policyStatus: device && state && !state.online ? '设备离线 · ' + policyStatus : policyStatus};
    if (!state) this.policyBase = null;
    if (state && (!this.dirty || resetPolicy)) {
      this.revision = state.revision;
      this.policyBase = state.policy;
      this.dirty = false;
      const minutes = String(state.policy.daily_minutes);
      const words = state.policy.words.join('\n');
      if (minutes !== this.data.minutes) patch.minutes = minutes;
      if (words !== this.data.words) patch.words = words;
    }
    this.policyConflict = state && this.dirty && state.revision !== this.revision ? state : null;
    if (this.policyConflict) {
      const {daily_minutes: minutes, words} = state.policy;
      patch.policyConflict = '最新设置 · ' + (minutes ? `每日 ${minutes} 分钟` : '每日不限时') +
        ' · 封禁词 ' + (words.join('、') || '无');
    } else patch.policyConflict = '';
    this.setData(patch);
  },
  resolvePolicyConflict(keepDraft) {
    if (!this.policyConflict || this.data.busy) return;
    const {minutes, words} = this.data;
    const draft = {};
    if (keepDraft && minutes !== String(this.policyBase.daily_minutes)) draft.minutes = minutes;
    if (keepDraft && words !== this.policyBase.words.join('\n')) draft.words = words;
    this.showPolicy(this.policyConflict, true, this.policyDevice);
    this.dirty = Object.keys(draft).length > 0;
    this.setData({...draft, message: keepDraft ? '已保留编辑，请核对后保存。' : '已载入最新设置。'});
  },
  keepPolicyDraft() { this.resolvePolicyConflict(true); },
  useLatestPolicy() { this.resolvePolicyConflict(false); },
  showLinks() {
    const data = this.data;
    const device = data.householdDevices[data.deviceIndex];
    const child = data.manageChildren[data.managedChildIndex];
    const matching = device?.id && child?.id ? Object.keys(device.links).find(code => device.links[code] === child.id) : '';
    const available = device?.id && child?.id && !matching ? device.profiles.filter(code => !device.links[code]) : [];
    const linkStatus = !device?.id || !child?.id ? ''
      : matching ? `已关联 ${matching}${device.profiles.includes(matching) ? '' : ' · 设备当前未同步此档案'}`
      : !device.synced ? '等待设备首次同步。'
      : available.length ? '请对照设备管理页显示的档案代号。' : '该设备暂无可关联的档案。';
    const profileChoices = available.length ? ['选择设备档案', ...available] : [];
    const profileIndex = Math.max(0, profileChoices.indexOf(data.profileChoices[data.profileIndex]));
    this.setData({profileChoices, profileIndex,
      linkStatus, linked: Boolean(matching)});
  },
  async load(initial = false) {
    this.reportQuery = '';
    this.setData({reportPDFReady: false});
    const data = this.data;
    const period = data.period ? 'month' : 'week';
    const group = data.groupIndex ? data.groups[data.groupIndex] : '';
    let device = data.householdDevices[data.deviceIndex]?.id;
    let child = data.householdChildren[data.childIndex]?.id;
    let query = '?period=' + period;
    if (!initial) query += '&date=' + encodeURIComponent(data.date);
    if (group) query += '&group=' + encodeURIComponent(group);
    let state;
    try {
      state = await this.request(query + (device ? '&device=' + encodeURIComponent(device) : '') +
        (child ? '&child=' + encodeURIComponent(child) : ''));
    } catch (error) {
      if (error.status !== 404 || (!device && !child)) throw error;
      device = child = '';
      this.dirty = false;
      this.showPolicy(null);
      state = await this.request(query);
      this.setData({message: '已清除失效的设备或儿童筛选。'});
    }
    const family = state.role === 'household_guardian';
    const cohort = state.role === 'cohort_teacher';
    const status = family ? familyStatus(state.devices, state.children.length)
      : cohort ? `已收到 ${state.coverage.synced}/${state.coverage.devices} 台设备的统计 · ${state.coverage.online} 台在线`
      : deviceStatus(state, state.safety);
    const groups = ['全部班级', ...(state.report ? state.report.groups : [])];
    const groupIndex = Math.max(0, groups.indexOf(group));
    const devices = family ? [{id: '', label: '选择设备'}, ...state.devices] : [];
    const children = family ? [{id: '', label: '全部儿童'}, ...state.children] : [];
    const manageChildren = family ? [{id: '', label: '选择要管理的儿童'}, ...state.children] : [];
    const previousChild = data.manageChildren[data.managedChildIndex];
    const managedChildIndex = previousChild?.id
      ? Math.max(0, manageChildren.findIndex(item => item.id === previousChild.id)) : 0;
    const managedChild = managedChildIndex ? manageChildren[managedChildIndex] : null;
    const renameName = managedChild && data.renameName !== previousChild.label ? data.renameName : managedChild?.label || '';
    this.setData({connected: true, family, cohort, label: state.label, status, groups, groupIndex, report: state.report || null,
      reportMessage: state.report ? '' : '设备完成首次同步后可查看。',
      householdDevices: devices, householdChildren: children, manageChildren, managedChildIndex, renameName,
      deviceIndex: Math.max(0, devices.findIndex(item => item.id === device)),
      childIndex: Math.max(0, children.findIndex(item => item.id === child)),
      date: initial && state.day ? period === 'month' ? state.day.slice(0, 7) : state.day : data.date});
    this.showPolicy(family ? state.device : state.role === 'guardian' ? state : null, initial, device);
    if (state.report?.start) {
      const start = state.report.start;
      this.reportQuery = 'period=' + period + '&date=' + (period === 'month' ? start.slice(0, 7) : start)
        + (group ? '&group=' + encodeURIComponent(group) : '') + (device ? '&device=' + encodeURIComponent(device) : '')
        + (child ? '&child=' + encodeURIComponent(child) : '');
      this.setData({reportPDFReady: true});
    }
    this.safetyTicket = (this.safetyTicket || 0) + 1;
    this.showSafety(state.safety);
    this.showLinks();
  },
  openReport() {
    if (!this.data.report || !this.reportQuery) return;
    return this.run(() => this.request.openReport(this.reportQuery));
  },
  async changeFamily(action, fields, message, after) {
    await this.request('/family', {action, ...fields});
    this.clearReport();
    if (after) after();
    await this.load();
    this.setData({message});
  },
  async confirmFamilyChange(title, content, action) {
    const request = this.request;
    const confirmed = await new Promise(resolve => wx.showModal({
      title, content, success: ({confirm}) => resolve(confirm), fail: () => resolve(false),
    }));
    if (confirmed && request === this.request && this.data.family) return this.run(action);
  },
  attachDevice() {
    return this.run(async () => {
      const key = this.data.deviceKey.trim();
      this.setData({deviceKey: ''});
      await this.changeFamily('attach_device', {key}, '设备已加入家庭。');
    });
  },
  addChild() {
    return this.run(() => this.changeFamily('add_child', {label: this.data.childName.trim()}, '儿童档案已保存。',
      () => this.setData({childName: ''})));
  },
  detachDevice() {
    const device = this.data.householdDevices[this.data.deviceIndex];
    if (!device?.id) return;
    return this.confirmFamilyChange('移出设备', `移出「${device.label}」会解除该设备在此家庭的档案关联。`, () =>
      this.changeFamily('detach_device', {device: device.id}, '设备已移出家庭。', () => {
        this.dirty = false;
        this.showPolicy(null);
        this.setData({deviceIndex: 0, profileIndex: 0});
        this.showLinks();
      }));
  },
  renameChild() {
    const child = this.data.manageChildren[this.data.managedChildIndex];
    const label = this.data.renameName.trim();
    if (!child?.id || !label) return;
    return this.run(() => this.changeFamily('rename_child', {child: child.id, label}, '称呼已保存。',
      () => this.setData({renameName: child.label})));
  },
  removeChild() {
    const child = this.data.manageChildren[this.data.managedChildIndex];
    if (!child?.id) return;
    return this.confirmFamilyChange('移除家庭档案', `移除「${child.label}」会解除跨设备关联，设备上的学习记录仍会保留。`, () =>
      this.changeFamily('remove_child', {child: child.id}, '家庭档案已移除。', () => {
        const {childIndex, householdChildren} = this.data;
        this.setData({managedChildIndex: 0, renameName: '', profileIndex: 0,
          childIndex: householdChildren[childIndex]?.id === child.id ? 0 : childIndex});
        this.showLinks();
      }));
  },
  linkProfile() {
    const data = this.data;
    const child = data.manageChildren[data.managedChildIndex]?.id;
    const device = data.householdDevices[data.deviceIndex]?.id;
    if (!child || !device || !data.profileIndex) return;
    return this.run(() => this.changeFamily('link_profile', {child, device, profile: data.profileChoices[data.profileIndex]},
      '儿童档案已关联。'));
  },
  unlinkProfile() {
    const data = this.data;
    const child = data.manageChildren[data.managedChildIndex]?.id;
    const device = data.householdDevices[data.deviceIndex]?.id;
    if (!child || !device || !data.linked) return;
    return this.confirmFamilyChange('解除档案关联', '该设备档案会退出此儿童的跨设备报告。', () =>
      this.changeFamily('unlink_profile', {child, device}, '已解除档案关联。'));
  },
  savePolicy() {
    if (this.policyConflict) return;
    return this.run(async () => {
      const value = this.data.minutes.trim();
      const minutes = Number(value);
      if (!/^\d{1,4}$/.test(value) || minutes > 1440) throw Error('请输入 0 至 1440 分钟。');
      const words = this.data.words.split('\n').map(word => word.trim()).filter(Boolean);
      try {
        const device = this.policyDevice;
        if (this.data.family && (!device || device !== this.data.householdDevices[this.data.deviceIndex]?.id)) {
          throw Error('请重新选择要管理的设备。');
        }
        const path = device ? '/policy?device=' + encodeURIComponent(device) : '/policy';
        this.showPolicy(await this.request(path, {revision: this.revision, daily_minutes: minutes, words}), true, device);
        this.setData({message: '设置已保存。'});
      } catch (error) {
        if (error.status === 409) {
          if (error.current) this.showPolicy(error.current, false, this.policyDevice);
          else await this.load();
        }
        throw error;
      }
    });
  },
});
