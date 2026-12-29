"""对照 SQL 返回的实际权限，不依赖控制台的默认授权。"""
import re

SCHEMA_VERSION = "2026-12-29"

RLS_TABLES = ("datasets", "profiles", "invite_codes", "gfs_cache", "vision_usage",
              "admin_audit_log", "schema_version", "outbound_usage", "vision_calls")
TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE",
                    "REFERENCES", "TRIGGER", "MAINTAIN")
USER_GRANTS = {"datasets": {"SELECT", "DELETE"}, "profiles": {"SELECT"},
               "vision_usage": {"SELECT"}}
USER_FUNCTIONS = ("save_dataset", "get_storage_usage", "get_storage_quota",
                  "get_vision_quota", "begin_vision_call", "begin_outbound_call")
SERVICE_REQUIRED_FUNCTIONS = (
    "settle_vision_call", "put_gfs_cache", "get_gfs_cache", "claim_invite_code",
    "is_invite_code_valid", "consume_invite_code", "release_invite_code",
    "security_selfcheck",
)
AUTHENTICATED_FORBIDDEN_FUNCTIONS = SERVICE_REQUIRED_FUNCTIONS + (
    "record_vision_usage", "handle_new_user", "set_updated_at",
)
ANON_FORBIDDEN_FUNCTIONS = USER_FUNCTIONS + AUTHENTICATED_FORBIDDEN_FUNCTIONS
SECURITY_DEFINER_FUNCTIONS = tuple(f for f in ANON_FORBIDDEN_FUNCTIONS if f != "set_updated_at")

# pg_policies 输出的子查询表达式在不同版本上空格、别名格式有差异。
_OWNER = "((selectauth.uid())=user_id)"
POLICIES = {
    "datasets_owner_only": ("datasets", "ALL", ["authenticated"], _OWNER, _OWNER),
    "profiles_select_self": ("profiles", "SELECT", ["authenticated"], _OWNER, None),
    "profiles_insert_service": ("profiles", "INSERT", ["service_role"], None, "true"),
    "vision_usage_select_self": ("vision_usage", "SELECT", ["authenticated"], _OWNER, None),
}


def _expression(value):
    if value is None:
        return None
    return re.sub(r"\s+", "", str(value).lower()).replace("auth.uid()asuid", "auth.uid()")


def _section(report, name):
    obj = report.get(name)
    return obj if isinstance(obj, dict) else {}


def selfcheck_problems(report):
    """对照业务表、策略、函数和序列。缺项、非布尔值、函数重载均需核对。"""
    if not isinstance(report, dict):
        return ["安全自检返回值格式错误"]
    problems = []
    if report.get("schema_version") != SCHEMA_VERSION:
        problems.append(f"请核对工作台数据库版本，当前代码需要 {SCHEMA_VERSION}。")
    rls = _section(report, "rls")
    grants = _section(report, "table_privileges")
    for table in RLS_TABLES:
        if rls.get(table) is not True:
            problems.append(f"表 {table} 未启用 RLS")
        for role in ("anon", "authenticated"):
            for priv in TABLE_PRIVILEGES:
                expected = role == "authenticated" and priv in USER_GRANTS.get(table, ())
                key = f"{table}.{role}.{priv}"
                if grants.get(key) is not expected:
                    problems.append(f"权限项 {key} 缺失或与授权清单不符")
    if report.get("audit_sequence_exposed") is not False:
        problems.append("审计序列权限异常或缺失")

    functions = _section(report, "functions")
    definitions = _section(report, "definer_functions")
    for name in ANON_FORBIDDEN_FUNCTIONS:
        fn = _section(functions, name)
        required = {"anon": False, "authenticated": name in USER_FUNCTIONS}
        if name in SERVICE_REQUIRED_FUNCTIONS or name in USER_FUNCTIONS:
            required["service_role"] = True
        elif name == "record_vision_usage":
            required["service_role"] = False
        for role, expected in required.items():
            if fn.get(role) is not expected:
                problems.append(f"函数 {name} 对 {role} 的执行权缺失或异常")
        info = _section(definitions, name)
        if info.get("signatures") != 1 or info.get("security_definer") is not (name in SECURITY_DEFINER_FUNCTIONS):
            problems.append(f"函数 {name} 的签名数量或 SECURITY DEFINER 属性异常")
        path = str(info.get("search_path") or "").replace(" ", "")
        if path != "search_path=pg_catalog,pg_temp":
            problems.append(f"函数 {name} 的 search_path 应固定为 pg_catalog, pg_temp")

    policies = report.get("policies")
    if not isinstance(policies, list):
        return problems + ["自检报告缺少 policies 列表"]
    seen = set()
    for policy in policies:
        if not isinstance(policy, dict):
            problems.append("策略格式错误")
            continue
        name = str(policy.get("name", "?"))
        if policy.get("table") and policy["table"] not in RLS_TABLES:
            continue
        actual = (policy.get("table"), policy.get("cmd"), policy.get("roles"),
                  _expression(policy.get("qual")), _expression(policy.get("with_check")))
        if name in seen or POLICIES.get(name) != actual:
            problems.append(f"策略 {name} 的表、操作、授权角色或行条件异常")
        seen.add(name)
    for name in sorted(POLICIES.keys() - seen):
        problems.append(f"策略 {name} 未出现在自检报告中")
    return problems
