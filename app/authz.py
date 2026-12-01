"""Who may see or approve what. Pure functions so they are trivial to test."""


def _role(person: dict) -> str:
    return person.get("role", "employee")  # least privilege if a role is missing


def can_view(caller: dict, subject: dict) -> bool:
    if caller["id"] == subject["id"]:
        return True
    if _role(caller) == "hr_admin":
        return True
    return _role(caller) == "manager" and subject.get("manager_id") == caller["id"]


def can_approve(caller: dict, requester: dict) -> bool:
    if caller["id"] == requester["id"]:
        return False  # nobody approves their own leave, whatever their role
    return can_view(caller, requester) and _role(caller) in ("manager", "hr_admin")


def can_manage_members(caller: dict) -> bool:
    return caller.get("status") == "active" and caller.get("role") == "hr_admin"


def can_approve_membership(caller: dict, target: dict) -> bool:
    return (
        can_manage_members(caller)
        and caller.get("company_id") == target.get("company_id")
        and target.get("status") == "pending"
    )


def can_revoke_membership(caller: dict, target: dict, active_admin_count: int) -> bool:
    return (
        can_manage_members(caller)
        and caller.get("company_id") == target.get("company_id")
        and caller.get("user_id") != target.get("user_id")
        and target.get("status") in ("active", "pending")
        and not (target.get("role") == "hr_admin" and target.get("status") == "active" and active_admin_count <= 1)
    )
