"""Role names shared by local face and speaker recognition."""

import unicodedata

TRUSTED_ROLES = {"owner", "family"}
ROLES = TRUSTED_ROLES | {"guest"}


def role_fields(role="guest"):
    if not isinstance(role, str) or role not in ROLES:
        raise ValueError("身份角色必须是 owner、family 或 guest")
    return {"role": role, "is_owner": role == "owner", "is_family": role == "family"}


def name_key(name):
    return "".join(unicodedata.normalize("NFKC", name).casefold().split())
