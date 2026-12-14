"""설정 파일(JSON) 읽기·검증·한 값 고쳐 쓰기. 비밀값(키·토큰)은 파일 경로로만 받고 이 모듈은 열지 않는다."""
import copy
import errno
import json
import os
import re
import tempfile
import urllib.parse

MODES = ("dryrun", "mock", "real")
REAL_CONFIRM = "REAL-ORDERS-ON"
MIN_SEED = 500_000
MAX_SEED = 1_000_000_000
DEFAULT_ADD_SEED = 1_000_000
RATIO_RANGE = (0.05, 0.40)
CODE_RE = re.compile(r"^[0-9A-Z]{6}$")

DEFAULTS = {
    "mode": "dryrun",
    "real_confirm": "",
    "quote_env": "mock",
    "account_label": "",
    "account_no": "",
    "kiwoom": {"appkey_file": "", "secretkey_file": "", "timeout_s": 10, "query_retries": 3,
               "call_gap_s": 0.4, "token_refresh_before_s": 600},
    "db_path": "v29live.db",
    "db_synchronous": "FULL",
    "lock_path": "v29live.lock",
    "log_path": "v29live.log",
    "heartbeat_path": "",
    "market": {"start": "08:58", "end": "15:40", "bar_label": "auto", "bar_settle_s": 3,
               "max_quote_age_s": 75, "special_sessions": {}},
    "risk": {"daily_loss_limit_krw": None, "daily_loss_limit_pct": 5.0, "max_consecutive_errors": 5,
             "min_cash_reserve_krw": 0, "unknown_order_grace_bars": 3, "cancel_wait_bars": 3,
             "unknown_order_link": "halt",
             "watch_interval_s": 15, "order_cancel_after_s": 180, "quote_error_cancel_after_s": 60,
             "unknown_order_timeout_s": 180, "cancel_wait_timeout_s": 180, "query_failure_alert_s": 60,
             "alert_retry_interval_s": 30, "alert_failure_escalate_count": 3,
             "alert_fallback_webhook": "", "alert_fallback_log_path": "",
             "heartbeat_interval_s": 5, "heartbeat_stale_s": 30,
             "watchdog_poll_s": 10, "watchdog_alert_cooldown_s": 120, "db_unavailable_alert_s": 30,
             "db_fail_recent_s": 60,
             "watchdog_ping_url": "", "watchdog_ping_interval_s": 60, "watchdog_stale_s": 120,
             "expect_watchdog": None, "fallback_probe_interval_s": 21600,
             "fallback_receipt_max_age_h": 168, "allow_real_without_fallback_webhook": False},
    "exclude_symbols": [],
    "telegram": {"token_file": "", "token": "", "chat_id": "", "allowed_user_ids": [],
                 "input_timeout_s": 300, "confirm_timeout_s": 120, "poll": True},
    "symbols": [],
}


class ConfigError(ValueError):
    pass


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = _merge(base[k], v) if isinstance(base.get(k), dict) and isinstance(v, dict) else v
    return out


def validate_seed(v):
    if v is None or v == "":
        raise ConfigError("seed 가 비어 있음: 종목 시드(원)를 설정해야 시작합니다")
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ConfigError("seed 숫자가 아님: %r" % (v,)) from None
    if x != int(x):
        raise ConfigError("seed 는 원 단위 정수: %r" % (v,))
    if x < MIN_SEED:
        raise ConfigError("seed %s원 < 최소 %s원" % (format(int(x), ","), format(MIN_SEED, ",")))
    if x > MAX_SEED:
        raise ConfigError("seed %s원 > 최대 %s원" % (format(int(x), ","), format(MAX_SEED, ",")))
    return int(x)


def validate_ratio(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ConfigError("core_ratio 숫자가 아님: %r" % (v,)) from None
    lo, hi = RATIO_RANGE
    if not lo <= x <= hi:
        raise ConfigError("core_ratio %s 범위 밖 (%s~%s)" % (x, lo, hi))
    return x


def validate(c):
    if c["mode"] not in MODES:
        raise ConfigError("mode 는 %s 중 하나" % (MODES,))
    if c["mode"] == "real" and c.get("real_confirm") != REAL_CONFIRM:
        raise ConfigError('mode=real 은 real_confirm="%s" 를 함께 적어야 합니다' % REAL_CONFIRM)
    if c["quote_env"] not in ("mock", "real"):
        raise ConfigError("quote_env 는 mock/real")
    if c["mode"] == "mock" and c["quote_env"] != "mock":
        raise ConfigError("mode=mock 은 quote_env=mock 이어야 합니다 (모의 계좌는 모의 서버만)")
    account = c.get("account_no", "")
    if not isinstance(account, str) or (account and not re.fullmatch(r"[0-9]{10}", account.replace("-", ""))):
        raise ConfigError("account_no 는 비워 두거나 10자리 계좌번호로 설정")
    if c["mode"] == "real" and not account.strip():
        raise ConfigError("mode=real 은 account_no(10자리 계좌번호)를 반드시 설정해야 합니다")
    db_name = os.path.basename(str(c["db_path"])).lower()
    if not db_name.endswith(".db") or db_name == "orders.db" or re.fullmatch(r"r[0-9]+.*\.db", db_name):
        raise ConfigError("db_path 는 v29 전용 .db 파일이어야 합니다 (매직스플릿 orders.db·계좌 DB 이름 금지): %s" % db_name)
    paths = [os.path.abspath(str(c[k])) for k in ("db_path", "lock_path", "log_path")]
    if len(set(paths)) != 3:
        raise ConfigError("db_path·lock_path·log_path 는 서로 다른 파일이어야 합니다")
    hbp = str(c.get("heartbeat_path") or "").strip()
    if hbp and os.path.abspath(hbp) in set(paths):
        raise ConfigError("heartbeat_path 는 db_path·lock_path·log_path 와 달라야 합니다")
    c["heartbeat_path"] = hbp
    if c["market"]["bar_label"] not in ("auto", "start", "end"):
        raise ConfigError("market.bar_label 은 auto/start/end")
    if not c["symbols"]:
        raise ConfigError("symbols 가 비어 있음")
    seen = set()
    excl = {str(x) for x in c.get("exclude_symbols") or []}
    for s in c["symbols"]:
        code = str(s.get("code", ""))
        if not CODE_RE.match(code):
            raise ConfigError("종목코드 형식 이상: %r" % code)
        if code in seen:
            raise ConfigError("같은 종목이 두 번: %s" % code)
        if code in excl and not s.get("allow_excluded"):
            raise ConfigError("%s 는 exclude_symbols(다른 프로그램이 다루는 종목)에 있어 거부" % code)
        seen.add(code)
        s["code"] = code
        s["seed"] = validate_seed(s.get("seed"))
        s["core_ratio"] = validate_ratio(s.get("core_ratio", 0.19))
        if s.get("market", "KOSPI") not in ("KOSPI", "KOSDAQ"):
            raise ConfigError("%s market 은 KOSPI/KOSDAQ" % code)
        s.setdefault("market", "KOSPI")
        if not isinstance(s.get("etf"), bool):
            raise ConfigError("%s etf 는 true/false 로 명시" % code)
        s.setdefault("enabled", True)
        s.setdefault("name", code)
    r = c["risk"]
    if r.get("unknown_order_link") not in ("sole_candidate", "halt"):
        raise ConfigError("risk.unknown_order_link 는 sole_candidate/halt")
    if r["daily_loss_limit_krw"] is None and r["daily_loss_limit_pct"] is None:
        raise ConfigError("risk.daily_loss_limit_krw 또는 daily_loss_limit_pct 중 하나는 있어야 합니다")
    for k in ("watch_interval_s", "order_cancel_after_s", "quote_error_cancel_after_s",
              "unknown_order_timeout_s", "cancel_wait_timeout_s", "query_failure_alert_s",
              "heartbeat_interval_s", "heartbeat_stale_s", "watchdog_poll_s", "db_unavailable_alert_s", "db_fail_recent_s"):
        try:
            v = float(r.get(k))
        except (TypeError, ValueError):
            raise ConfigError("risk.%s 는 양수여야 합니다" % k) from None
        if not (v > 0):
            raise ConfigError("risk.%s 는 0보다 커야 합니다" % k)
        r[k] = v
    for k, default_v in (("alert_retry_interval_s", 30), ("watchdog_alert_cooldown_s", 120)):
        try:
            non_neg = float(r.get(k, default_v))
        except (TypeError, ValueError):
            raise ConfigError("risk.%s 는 0 이상 숫자여야 합니다" % k) from None
        if non_neg < 0:
            raise ConfigError("risk.%s 는 0 이상이어야 합니다" % k)
        r[k] = non_neg
    try:
        esc = int(r.get("alert_failure_escalate_count", 3))
    except (TypeError, ValueError):
        raise ConfigError("risk.alert_failure_escalate_count 는 1 이상 정수여야 합니다") from None
    if esc < 1:
        raise ConfigError("risk.alert_failure_escalate_count 는 1 이상이어야 합니다")
    r["alert_failure_escalate_count"] = esc
    wh = str(r.get("alert_fallback_webhook") or "").strip()
    if wh:
        if any(ch.isspace() for ch in wh):
            raise ConfigError("risk.alert_fallback_webhook 에 공백을 넣을 수 없습니다")
        parsed = urllib.parse.urlsplit(wh)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ConfigError("risk.alert_fallback_webhook 은 유효한 http:// 또는 https:// URL 이어야 합니다")
    r["alert_fallback_webhook"] = wh
    ping = str(r.get("watchdog_ping_url") or "").strip()
    if ping:
        if any(ch.isspace() for ch in ping):
            raise ConfigError("risk.watchdog_ping_url 에 공백을 넣을 수 없습니다")
        parsed = urllib.parse.urlsplit(ping)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ConfigError("risk.watchdog_ping_url 은 유효한 http:// 또는 https:// URL 이어야 합니다")
    r["watchdog_ping_url"] = ping
    for k, default_v in (("watchdog_ping_interval_s", 60), ("watchdog_stale_s", 120)):
        try:
            v = float(r.get(k, default_v))
        except (TypeError, ValueError):
            raise ConfigError("risk.%s 는 양수여야 합니다" % k) from None
        if not (v > 0):
            raise ConfigError("risk.%s 는 0보다 커야 합니다" % k)
        r[k] = v
    for k, default_v in (("fallback_probe_interval_s", 21600), ("fallback_receipt_max_age_h", 168)):
        try:
            v = float(r.get(k, default_v))
        except (TypeError, ValueError):
            raise ConfigError("risk.%s 는 0 이상 숫자여야 합니다 (0=끔)" % k) from None
        if v < 0:
            raise ConfigError("risk.%s 는 0 이상이어야 합니다 (0=끔)" % k)
        r[k] = v
    ew = r.get("expect_watchdog")
    if ew is not None and not isinstance(ew, bool):
        raise ConfigError("risk.expect_watchdog 는 true/false/null(실전만 true) 이어야 합니다")
    if not isinstance(r.get("allow_real_without_fallback_webhook", False), bool):
        raise ConfigError("risk.allow_real_without_fallback_webhook 는 true/false 로 명시")
    flp = str(r.get("alert_fallback_log_path") or "").strip()
    if flp and os.path.abspath(flp) in set(paths) | {resolve_heartbeat_path(c)}:
        raise ConfigError("risk.alert_fallback_log_path 는 db_path·lock_path·log_path·heartbeat_path 와 달라야 합니다")
    r["alert_fallback_log_path"] = flp
    t = c["telegram"]
    t["allowed_user_ids"] = [int(x) for x in t.get("allowed_user_ids") or []]
    return c


def resolve_heartbeat_path(c):
    """Return configured heartbeat_path or default next to db_path."""
    hbp = str(c.get("heartbeat_path") or "").strip()
    if hbp:
        return os.path.abspath(hbp)
    return os.path.abspath(str(c["db_path"])) + ".heartbeat.json"


def alert_warnings(c):
    """Return clear configuration warnings when fallback alert defaults remain empty."""
    warnings = []
    r = c.get("risk") or {}
    t = c.get("telegram") or {}
    wh = str(r.get("alert_fallback_webhook") or "").strip()
    flp = str(r.get("alert_fallback_log_path") or "").strip()
    has_tg = bool((t.get("token") or t.get("token_file")) and t.get("chat_id"))
    if not wh:
        warnings.append(
            "risk.alert_fallback_webhook 이 비어 있습니다: 텔레그램 장애·프로세스 중단 시 외부 사용자 전달 경로가 없습니다."
        )
    if not flp:
        warnings.append(
            "risk.alert_fallback_log_path 가 비어 있습니다: 텔레그램 장애 시 별도 대체 알림 JSONL 파일이 기록되지 않습니다."
        )
    if not has_tg and not wh:
        warnings.append(
            "텔레그램과 risk.alert_fallback_webhook 이 모두 비어 있어 외부 사용자 알림 채널이 전혀 없습니다."
        )
    return warnings


def resolve_watchdog_state_path(c):
    """감시견 상태·생존신호 파일. 감시견만 쓰고, 매매 프로세스는 읽기만 한다."""
    return resolve_heartbeat_path(c) + ".watchdog.json"


def resolve_fallback_receipt_path(c):
    """대체 알림 수신 확인 기록. 사람이 --fallback-test / --fallback-confirm 으로만 바꾼다."""
    return resolve_heartbeat_path(c) + ".fallback_receipt.json"


def expect_watchdog(c):
    """매매 프로세스가 감시견 생존을 확인해야 하는지. 기본값(null)은 실전(real)만 true."""
    v = (c.get("risk") or {}).get("expect_watchdog")
    return (c.get("mode") == "real") if v is None else bool(v)


def watchdog_warnings(c):
    """감시견 자체의 외부 감지 경로(dead-man ping)가 비어 있을 때 경고."""
    r = c.get("risk") or {}
    out = []
    if not str(r.get("watchdog_ping_url") or "").strip():
        out.append(
            "risk.watchdog_ping_url 이 비어 있습니다: 감시견 자체가 멈추거나 서버가 꺼지면 외부에서 감지할 경로가 "
            "systemd 재시작과 매매 프로세스의 감시견 확인뿐입니다 (서버 전체 중단은 감지 못 함)."
        )
    return out


def real_start_blockers(c):
    """실전 시작을 막는 사유 목록. 비어 있으면 시작 가능."""
    out = []
    if c.get("mode") != "real":
        return out
    r = c.get("risk") or {}
    if not str(r.get("alert_fallback_webhook") or "").strip() and not r.get("allow_real_without_fallback_webhook"):
        out.append(
            "mode=real 인데 risk.alert_fallback_webhook 이 비어 있습니다. 텔레그램 장애·프로세스 중단 때 외부 전달 경로가 "
            "없으므로 실전 시작을 거부합니다. 웹훅을 설정하거나, 위험을 알고 진행하려면 "
            "risk.allow_real_without_fallback_webhook=true 를 명시하세요."
        )
    return out


def resolve_runtime_path(c):
    """런타임 설정 오버라이드 파일 경로(텔레그램 시드/코어비율/종목 추가 영속). db_path 옆의 쓰기 가능 경로."""
    return os.path.abspath(str(c["db_path"])) + ".runtime.json"


def _is_readonly_error(exc):
    return isinstance(exc, PermissionError) or getattr(exc, "errno", None) in (errno.EACCES, errno.EPERM, errno.EROFS)


def _same_value(a, b):
    if a is None or b is None:
        return a is b
    try:
        return abs(float(a) - float(b)) <= 1e-9
    except (TypeError, ValueError):
        return a == b


def _load_runtime(rt_path):
    if not rt_path or not os.path.exists(rt_path):
        return {"symbols": {}, "added_symbols": []}
    try:
        with open(rt_path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise ConfigError("런타임 설정 파일 읽기 오류(%s): %s" % (rt_path, e)) from None
    if not isinstance(data, dict):
        raise ConfigError("런타임 설정 파일 형식 오류(%s): JSON 객체여야 함" % rt_path)
    syms = data.get("symbols") or {}
    added = data.get("added_symbols") or []
    if not isinstance(syms, dict) or not isinstance(added, list):
        raise ConfigError("런타임 설정 파일 형식 오류(%s)" % rt_path)
    return {"symbols": syms, "added_symbols": added}


def _apply_runtime_overrides_data(merged, rt):
    syms = rt.get("symbols") or {}
    added = rt.get("added_symbols") or []
    if not syms and not added:
        return merged
    for s in merged.get("symbols") or []:
        code = str(s.get("code", ""))
        ov = syms.get(code)
        if not isinstance(ov, dict):
            continue
        for field in ("seed", "core_ratio"):
            if field not in ov:
                continue
            entry = ov[field]
            if isinstance(entry, dict) and "value" in entry:
                if "base" in entry:
                    cur = s.get(field)
                    if _same_value(cur, entry["base"]) or _same_value(cur, entry["value"]):
                        s[field] = entry["value"]
                else:
                    s[field] = entry["value"]
            elif entry is not None and not isinstance(entry, dict):
                s[field] = entry
    existing_codes = {str(x.get("code", "")) for x in merged.get("symbols") or []}
    excl = {str(x) for x in merged.get("exclude_symbols") or []}
    for spec in added:
        if not isinstance(spec, dict):
            raise ConfigError("런타임 설정 added_symbols 항목 형식 오류")
        code = str(spec.get("code", ""))
        if code in existing_codes or (code in excl and not spec.get("allow_excluded")):
            continue
        item = copy.deepcopy(spec)
        ov = syms.get(code)
        if isinstance(ov, dict):
            for field in ("seed", "core_ratio"):
                entry = ov.get(field)
                if isinstance(entry, dict) and "value" in entry:
                    item[field] = entry["value"]
                elif entry is not None and not isinstance(entry, dict):
                    item[field] = entry
        merged.setdefault("symbols", []).append(item)
        existing_codes.add(code)
    return merged


def _apply_runtime_overrides(merged, rt_path):
    return _apply_runtime_overrides_data(merged, _load_runtime(rt_path))


def load(path):
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    merged = _merge(DEFAULTS, raw)
    rt_path = resolve_runtime_path(merged)
    merged = _apply_runtime_overrides(merged, rt_path)
    c = validate(merged)
    c["_path"] = os.path.abspath(path)
    c["_runtime_path"] = rt_path
    return c


def _effective_symbol_value(sym, rt, code, field):
    ov = (rt.get("symbols") or {}).get(code)
    if isinstance(ov, dict) and field in ov:
        entry = ov[field]
        if isinstance(entry, dict) and "value" in entry:
            return entry["value"]
        if not isinstance(entry, dict):
            return entry
    return sym.get(field)


def _drop_runtime_field(rt, code, field):
    syms = rt.get("symbols") or {}
    ov = syms.get(code)
    if not isinstance(ov, dict) or field not in ov:
        return False
    ov.pop(field, None)
    if not ov:
        syms.pop(code, None)
    return True


def _ensure_parent(path):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)


def write_symbol_value(path, code, field, value, runtime_path=None):
    """설정 파일(쓰기 불가 시 런타임 오버라이드 파일)에 한 종목의 한 값을 원자적으로 기록한다. -> 이전 값"""
    if field not in ("seed", "core_ratio"):
        raise ConfigError("바꿀 수 없는 항목: %s" % field)
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    merged_base = _merge(DEFAULTS, copy.deepcopy(raw))
    rt_path = runtime_path or resolve_runtime_path(merged_base)
    rt = _load_runtime(rt_path)
    raw_sym = next((s for s in raw.get("symbols", []) if str(s.get("code")) == code), None)
    added_sym = next((s for s in rt["added_symbols"] if str(s.get("code")) == code), None)
    if raw_sym is None and added_sym is None:
        raise ConfigError("설정 파일에 %s 가 없음" % code)

    if raw_sym is not None:
        base_val = raw_sym.get(field)
        old = _effective_symbol_value(raw_sym, rt, code, field)
        raw_sym[field] = value
        candidate = _apply_runtime_overrides_data(_merge(DEFAULTS, copy.deepcopy(raw)), copy.deepcopy(rt))
        for s in candidate.get("symbols", []):
            if str(s.get("code")) == code:
                s[field] = value
        validate(candidate)
        try:
            _atomic_write(path, raw)
        except OSError as e:
            if not _is_readonly_error(e) or not rt_path:
                raise
            rt["symbols"].setdefault(code, {})[field] = {"value": value, "base": base_val}
            _ensure_parent(rt_path)
            _atomic_write(rt_path, rt)
            return old
        if _drop_runtime_field(rt, code, field):
            if rt["symbols"] or rt["added_symbols"]:
                _atomic_write(rt_path, rt)
            elif os.path.exists(rt_path):
                os.unlink(rt_path)
        return old

    old = _effective_symbol_value(added_sym, rt, code, field)
    added_sym[field] = value
    _drop_runtime_field(rt, code, field)
    validate(_apply_runtime_overrides_data(_merge(DEFAULTS, copy.deepcopy(raw)), copy.deepcopy(rt)))
    _ensure_parent(rt_path)
    _atomic_write(rt_path, rt)
    return old


def _atomic_write(path, raw):
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".cfg-", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(raw, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def add_symbol(path, spec, runtime_path=None, allow_excluded=True):
    """설정 파일(쓰기 불가 시 런타임 오버라이드 파일) symbols 끝에 한 종목 추가. 다음 재시작 때 반영."""
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    merged_base = _merge(DEFAULTS, copy.deepcopy(raw))
    rt_path = runtime_path or resolve_runtime_path(merged_base)
    rt = _load_runtime(rt_path)
    new_entry = {k: spec[k] for k in ("code", "seed", "core_ratio", "market", "etf", "enabled")}
    code = str(new_entry["code"])
    if spec.get("name"):
        new_entry["name"] = str(spec["name"])
    excl = {str(x) for x in merged_base.get("exclude_symbols") or []}
    if allow_excluded and (code in excl or spec.get("allow_excluded")):
        new_entry["allow_excluded"] = True
    if any(str(s.get("code")) == code for s in raw.get("symbols", [])) or any(
            str(s.get("code")) == code for s in rt["added_symbols"]):
        raise ConfigError("같은 종목이 두 번: %s" % code)
    raw_copy = copy.deepcopy(raw)
    raw_copy.setdefault("symbols", []).append(dict(new_entry))
    validate(_apply_runtime_overrides_data(_merge(DEFAULTS, raw_copy), copy.deepcopy(rt)))
    try:
        _atomic_write(path, raw_copy)
        return
    except OSError as e:
        if not _is_readonly_error(e) or not rt_path:
            raise
    rt["added_symbols"].append(new_entry)
    validate(_apply_runtime_overrides_data(_merge(DEFAULTS, copy.deepcopy(raw)), copy.deepcopy(rt)))
    _ensure_parent(rt_path)
    _atomic_write(rt_path, rt)


def read_secret_file(path, what):
    """실행 시점에만 읽는다. 값은 로그·예외 메시지에 넣지 않는다."""
    if not path:
        raise ConfigError("%s 경로가 없음" % what)
    try:
        with open(path, encoding="utf-8-sig") as f:
            v = f.read().strip()
    except OSError as e:
        raise ConfigError("%s 파일을 읽을 수 없음: %s (%s)" % (what, path, e.strerror or type(e).__name__)) from None
    if not v:
        raise ConfigError("%s 파일이 비어 있음: %s" % (what, path))
    return v
