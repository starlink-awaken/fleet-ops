#!/usr/bin/env bash
# lmstudio-resident-guard.sh -- 中枢(unit-mac-03)LM Studio 常驻模型守护。
#
# 为什么需要它(2026-12-08 实测根因):
#   中枢 ~/.lmstudio/settings.json 的 developer.jitModelTTL = {"enabled": true, "ttlSeconds": 1800}
#   => JIT 载入的模型空闲 30 分钟就被自动卸载。
#   => 网关请求 google/gemma-4-e4b / qwen/qwen3-vl-4b 时, LM Studio 不报 400,
#      而是静默回落到当时池里唯一还在的那个模型(实测是 glm-ocr)
#      => 复测拿到 http=200 但 system_fingerprint=glm-ocr => 路由名对, 模型错。
#   => 本守护把网关要用的三个 identifier 常驻, 并按硬顺序补载。
#
# 硬约束(改脚本前先读, 全部来自真机实测):
#   (1) 载入顺序不可反: qwen(MLX) -> gemma -> glm-ocr。
#       反序触发 Metal 显存不足(错误码 00000008, 即 kIOGPUCommandBufferCallbackErrorOutOfMemory),
#       曾致 LM Studio 进程崩溃。
#   (2) 禁止任何批量卸载: lms 的批量卸载形态会连带卸载 LM Link 对端 y7000p 的模型
#       (实测输出 Unloading "google/gemma-4-12b-qat" on xia-y7000p)
#       => 本脚本一个卸载动作都没有, 只做 load。
#   (3) 上下文长度固定在 SSOT 文件里: qwen 32768 / gemma 65536 / glm-ocr 32768。
#       gemma 用默认 131072 会打爆 Metal。
#   (4) 判定在位必须按 identifier 精确匹配(不能按 modelKey 模糊匹配):
#       中枢是 LM Link 的一个 peer, lms ps 的输出里会出现对端 y7000p 的模型。
#
# 用法:
#   lmstudio-resident-guard.sh                 # 巡检一轮: 缺的按顺序补载
#   GUARD_CONF / GUARD_LOG / GUARD_LOCK / GUARD_STATE / GUARD_LMS 均可覆盖(测试用)。
#
# 退出码:
#   0 = 本轮正常结束(含"内存不足跳过"与"锁被占用跳过")
#   1 = 硬错误(SSOT 缺失 / lms 找不到 / 载入失败)
#   注意: 正常的"跳过"也返回 0 -- 否则 launchd 的 KeepAlive{SuccessfulExit=false}
#   会按 ThrottleInterval 反复重拉, 变成刷屏循环。
set -u

GUARD_CONF="${GUARD_CONF:-$HOME/.config/fleet-ops/lmstudio-resident-models.conf}"
GUARD_LOG="${GUARD_LOG:-$HOME/.local/share/fleet-ops/lmstudio-resident-guard.log}"
GUARD_LOCK="${GUARD_LOCK:-$HOME/.local/share/fleet-ops/lmstudio-resident-guard.lock}"
GUARD_STATE="${GUARD_STATE:-$HOME/.local/share/fleet-ops/lmstudio-resident-guard.state}"
GUARD_LMS="${GUARD_LMS:-$HOME/.lmstudio/bin/lms}"
GUARD_MIN_FREE_MB="${GUARD_MIN_FREE_MB:-2048}"
GUARD_RELOAD_COOLDOWN="${GUARD_RELOAD_COOLDOWN:-1800}"
# ⚠⚠ 2026-12-09(中枢实测): 实例面读取的**重试**次数。
#   实测 `lms ps` 偶发失败并返回空 stdout(LM Link peer 保活超时 / 与并发 lms 调用撞车)
#   ⇒ ⇒ **立即重试 100% 成功、间隔 0 秒** ⇒ ⇒ 故障是瞬时抖动 ⇒ ⇒ 必须重试。
#   ⚠ 3 次 × 1 秒退避 = 最坏多花 2 秒 ⇒ ⇒ 对 300 秒一轮的巡检完全可忽略。
GUARD_PS_ATTEMPTS="${GUARD_PS_ATTEMPTS:-3}"
GUARD_LOG_MAX_BYTES="${GUARD_LOG_MAX_BYTES:-1048576}"
HOST_TAG="unit-mac-03"

LMS_PS_OUT=""

# ---------------- 日志 ----------------

log() {
  local level="$1"; shift
  local ts size
  ts="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  mkdir -p "$(dirname "$GUARD_LOG")" 2>/dev/null || true
  if [ -f "$GUARD_LOG" ]; then
    size="$(wc -c < "$GUARD_LOG" 2>/dev/null | tr -d ' ')"
    case "$size" in ''|*[!0-9]*) size=0 ;; esac
    if [ "$size" -gt "$GUARD_LOG_MAX_BYTES" ]; then
      mv -f "$GUARD_LOG" "$GUARD_LOG.1" 2>/dev/null || true
    fi
  fi
  printf '%s level=%s host=%s pid=%s %s\n' "$ts" "$level" "$HOST_TAG" "$$" "$*" >> "$GUARD_LOG" 2>/dev/null || true
  printf '%s level=%s host=%s pid=%s %s\n' "$ts" "$level" "$HOST_TAG" "$$" "$*"
}

# ---------------- SSOT 读取(不 source, 只按 KEY=VALUE 取值) ----------------

conf_get() {
  local key="$1" val=""
  [ -f "$GUARD_CONF" ] || return 1
  val="$(sed -n "s/^${key}=//p" "$GUARD_CONF" 2>/dev/null | tail -n 1)"
  [ -n "$val" ] || return 1
  printf '%s\n' "$val"
}

# ⚠ 2026-12-09: 形状核对需要区分「字段缺省」与「字段存在但取值为空」。
#   conf 里 `MODEL_<n>_TTL=`(空) = **常驻**(不传 --ttl); 而 `MODEL_<n>_TTL` 这一行
#   整个不存在 = **未登记**(策略表没写)⇒ 形状核对跳过 TTL 这一项。
#   ⇒ conf_get 对空值返回 1 ⇒ 两者分不开 ⇒ 这里另给两个"存在性"读法。
conf_has() {
  local key="$1"
  [ -f "$GUARD_CONF" ] || return 1
  grep -q "^${key}=" "$GUARD_CONF" 2>/dev/null
}

# 打印该键的取值(可能是空串); 键不存在时返回 1。
conf_get_raw() {
  local key="$1" val=""
  [ -f "$GUARD_CONF" ] || return 1
  val="$(sed -n "s/^${key}=//p" "$GUARD_CONF" 2>/dev/null | tail -n 1)"
  printf '%s\n' "$val"
  grep -q "^${key}=" "$GUARD_CONF" 2>/dev/null
}

# ---------------- 互斥锁(mkdir 原子锁) ----------------

acquire_lock() {
  local pid=""
  if mkdir "$GUARD_LOCK" 2>/dev/null; then
    printf '%s\n' "$$" > "$GUARD_LOCK/pid" 2>/dev/null || true
    return 0
  fi
  # 锁已存在: 分辨"别人正在跑"与"上次被强杀留下的残留锁"
  if [ -f "$GUARD_LOCK/pid" ]; then
    pid="$(cat "$GUARD_LOCK/pid" 2>/dev/null || true)"
  fi
  if [ -n "$pid" ] && ! kill -0 "$pid" 2>/dev/null; then
    log WARN "event=stale_lock pid=$pid path=$GUARD_LOCK"
    rm -rf "$GUARD_LOCK" 2>/dev/null || true
    if mkdir "$GUARD_LOCK" 2>/dev/null; then
      printf '%s\n' "$$" > "$GUARD_LOCK/pid" 2>/dev/null || true
      return 0
    fi
  fi
  return 1
}

release_lock() {
  rm -f "$GUARD_LOCK/pid" 2>/dev/null || true
  rmdir "$GUARD_LOCK" 2>/dev/null || true
}

# ---------------- 内存口径 ----------------

mem_total_mb() {
  local bytes
  bytes="$(sysctl -n hw.memsize 2>/dev/null || true)"
  case "$bytes" in ''|*[!0-9]*) printf '0\n'; return 0 ;; esac
  printf '%s\n' "$((bytes / 1048576))"
}

mem_available_mb() {
  # vm_stat 口径: 可用页 = free + inactive + speculative + purgeable + freeable。
  # inactive/freeable 计入可用是偏乐观的估计, 但比只看 free 稳(缓存要回收)。
  # 非 macOS 没有 vm_stat => 返回 0, 调用方按 need=0 时照常执行。
  local page_size pages
  page_size="$(vm_stat 2>/dev/null | awk '/page size of/ {gsub(/[^0-9]/, "", $8); print $8; exit}')"
  case "$page_size" in ''|*[!0-9]*) page_size=4096 ;; esac
  pages="$(vm_stat 2>/dev/null | awk '
    /^Pages free:/        {gsub(/[^0-9]/, "", $3); f=$3}
    /^Pages inactive:/    {gsub(/[^0-9]/, "", $3); i=$3}
    /^Pages speculative:/ {gsub(/[^0-9]/, "", $3); s=$3}
    /^Pages purgeable:/   {gsub(/[^0-9]/, "", $3); p=$3}
    /^Pages freeable:/    {gsub(/[^0-9]/, "", $3); fb=$3}
    END {printf "%d", f+i+s+p+fb}
  ' 2>/dev/null || true)"
  case "$pages" in ''|*[!0-9]*) pages=0 ;; esac
  printf '%s\n' "$((pages * page_size / 1048576))"
}

# ---------------- 在位判定(按 identifier 精确匹配) ----------------

resolve_lms() {
  if [ -n "${GUARD_LMS:-}" ] && [ -x "$GUARD_LMS" ]; then
    printf '%s\n' "$GUARD_LMS"
    return 0
  fi
  if command -v lms >/dev/null 2>&1; then
    command -v lms
    return 0
  fi
  return 1
}

fetch_lms_ps() {
  local lms="$1"
  local attempt out
  # ⚠⚠⚥ 2026-12-09(中枢实测): `lms ps` 会**偶发**失败并返回**空 stdout**, 两种形态:
  #   (a) `Error: LM Link connection entered error state peer_keepalive_timeout`
  #       —— LM Link 对端 peer 保活超时;
  #   (b) `Error: This model has already been unloaded`
  #       —— 与另一个 `lms` 调用(卸载/载入)撞车。
  #   ⚠⚠ 实测**立即重试 100% 成功、间隔 0 秒** ⇒ ⇒ 故障是**瞬时抖动**
  #   ⇒ ⇒ 所以这里**重试**几轮再放弃 ⇒ ⇒ 否则一次抖动就白白丢掉一整轮巡检
  #   (⇒ ⇒ 漂移恰好撞上那一轮 ⇒ ⇒ `event=shape_drift` 观测不到 ⇒ ⇒
  #   ⇒ ⇒ 与纠正方的纠正动作**配不成对**)。
  for (( attempt = 1; attempt <= GUARD_PS_ATTEMPTS; attempt++ )); do
    LMS_PS_OUT="$("$lms" ps --json 2>/dev/null || true)"
    if [ -z "$LMS_PS_OUT" ]; then
      LMS_PS_OUT="$("$lms" ps 2>/dev/null || true)"
    fi
    # ⚠⚠⚥ **错误文本不能当数据解析**。
    #   实测中枢 `lms ps` 在 LM Link 对端 peer 超时时返回 rc=1 + stdout 空
    #   (stderr 才有 `Error: LM Link connection entered error state peer_keepalive_timeout`)
    #   ⇒ ⇒ 正常情况下两边都空 ⇒ ⇒ `[ -n ]` 判失败 ⇒ ⇒ 走 `event=lms_ps_failed` 整轮跳过。
    #   ⚠ 但只要哪个版本的 CLI 把错误写进 **stdout**, 上面的表格回退就会把错误文本
    #   当成实例表去解析 ⇒ ⇒ 形状全判成 unknown ⇒ ⇒ 可能误判成「漂移」或「不在位」。
    #   ⇒ ⇒ 这里显式拒收任何含 Error/error 的输出 ⇒ ⇒ 一律当「读不到」处理。
    case "$LMS_PS_OUT" in
      *Error*|*error*|*ERROR*) LMS_PS_OUT="" ;;
    esac
    [ -n "$LMS_PS_OUT" ] && return 0
    # ⚠ 还有一轮就放弃 ⇒ ⇒ 先歇一下再试(实测故障是瞬时的, 歇 1 秒就好)。
    [ "$attempt" -lt "$GUARD_PS_ATTEMPTS" ] && sleep 1
  done
  return 1
}

# ---------------- 实例面读取(按 identifier 取实例的形状与所在设备) ----------------
#
# ⚠⚠⚥ 2026-12-09 修掉的两个**叠加**的真 bug(旧实现两边都错 ⇒ 对端实例被误判成本机在位):
#
#   (1) **切分方式错**: 旧实现用 `RS = "}"` 切 JSON ⇒ 而 `lms ps --json` 的对象里
#       **含嵌套对象**(`"quantization":{"name":"Q8_0","bits":8}`)⇒ 嵌套对象的右花括号
#       同样触发切分 ⇒ `"identifier"` 与 `"deviceIdentifier"` **落到不同的块** ⇒
#       永远配不上 ⇒ 设备信息全部丢失。
#   (2) **字段名错**: `lms ps --json` 的设备字段是 **`deviceIdentifier`**(本机为 `null`,
#       对端 peer 为 peer 的设备 id)⇒ 旧实现找的是 `"device"`(表格输出里才有的列名)
#       ⇒ JSON 路径下**永远匹配不到**。
#
#   ⇒ ⇒ 合起来: 对端 y7000p 上同名的实例会被判成「本机在位」⇒ 常驻守护不补本地副本
#   ⇒ ⇒ 网关请求会落到对端实例(形状不同, 且对端会因 peer_keepalive_timeout 慢性掉线)。
#
#   现在改成: 先去掉嵌套对象, 再按 `},{` 切顶层对象; 设备字段两个名字都认
#   (`device` = 表格口径, `deviceIdentifier` = JSON 口径)。
#
# 输出格式: "ctx=<值|unknown> parallel=<值|unknown> ttl=<值|resident|unknown> device=<local|peer|unknown>"
instance_shape() {
  local want="$1"
  printf '%s\n' "$LMS_PS_OUT" | awk -v want="$want" '
    function denest(s) { gsub(/\{"[^"]*":[ ]*\{[^{}]*\}[ ]*\}/, "", s); return s }
    function jstr(obj, key,   re, s) {
      re = "\"" key "\"[ ]*:[ ]*\"[^\"]*\""
      if (match(obj, re)) {
        s = substr(obj, RSTART, RLENGTH)
        sub(/^"[^"]*"[ ]*:[ ]*"/, "", s)
        sub(/"$/, "", s)
        return s
      }
      return ""
    }
    function jnum(obj, key,   re, s) {
      re = "\"" key "\"[ ]*:[ ]*-?[0-9]+"
      if (match(obj, re)) {
        s = substr(obj, RSTART, RLENGTH)
        sub(/^"[^"]*"[ ]*:[ ]*/, "", s)
        return s
      }
      return "unknown"
    }
    function jnull(obj, key,   re) {
      re = "\"" key "\"[ ]*:[ ]*null"
      return match(obj, re) ? 1 : 0
    }
    function jhas(obj, key,   re) {
      re = "\"" key "\"[ ]*:"
      return match(obj, re) ? 1 : 0
    }
    function devof(obj,   d) {
      # ⚠ 两个字段名都认: "device" 是表格口径(JSON 里没有), "deviceIdentifier" 是 JSON 口径。
      if (jhas(obj, "device")) {
        d = jstr(obj, "device")
        if (d != "") return (tolower(d) ~ /local/) ? "local" : "peer"
        return "unknown"
      }
      if (jhas(obj, "deviceIdentifier")) {
        if (jnull(obj, "deviceIdentifier")) return "local"
        d = jstr(obj, "deviceIdentifier")
        return (d == "") ? "unknown" : "peer"
      }
      return "unknown"
    }
    function ttlof(obj) {
      if (!jhas(obj, "ttlMs")) return "unknown"
      if (jnull(obj, "ttlMs")) return "resident"
      return jnum(obj, "ttlMs")
    }
    {
      line = denest($0)
      n = split(line, parts, /\},[ ]*\{/)
      for (i = 1; i <= n; i++) {
        obj = parts[i]
        if (jstr(obj, "identifier") != want) continue
        ctx = jnum(obj, "contextLength")
        par = jnum(obj, "parallel")
        ttl = ttlof(obj)
        dev = devof(obj)
        if (dev == "local") {
          printf "ctx=%s parallel=%s ttl=%s device=%s\n", ctx, par, ttl, dev
          exit 0
        }
        if (found == 0) { fctx = ctx; fpar = par; fttl = ttl; fdev = dev; found = 1 }
      }
      if (found) {
        printf "ctx=%s parallel=%s ttl=%s device=%s\n", fctx, fpar, fttl, fdev
        exit 0
      }
    }
  ' 2>/dev/null || true
}

# 返回码: 0 = 在位(本机), 1 = 缺失, 2 = 只在对端 peer 上
# ⚠ 第二个参数可传 instance_shape 的结果(省一次解析); 不传则自己取。
resident_state() {
  local want="$1" shape="${2:-}" dev
  if [ -z "$shape" ]; then
    shape="$(instance_shape "$want")"
  fi
  dev="$(printf '%s\n' "$shape" | sed -n 's/.*device=\([^ ]*\).*/\1/p')"
  case "$dev" in
    local) return 0 ;;
    peer)  return 2 ;;
  esac
  # 兜底: JSON 结构变了也要能按 token 精确匹配
  if printf '%s\n' "$LMS_PS_OUT" | awk -v want="$want" '
        { gsub(/[{}\[\],:"]/, " "); for (i = 1; i <= NF; i++) if ($i == want) found = 1 }
        END { exit(found ? 0 : 1) }'; then
    return 0
  fi
  return 1
}

# ---------------- 形状核对(只观测, 不纠正) ----------------
#
# ⚠ 2026-12-09 新增。背景(§0.21): 2026-12-08 中枢的 gemma 被加载器按**旧硬编码口径**
#   (ctx 32768 / parallel 1 / ttl 1800)卸载重载 ⇒ 常驻实例的形状与 SSOT(65536/4/常驻)不符
#   ⇒ 而守护**只按 identifier 判在位** ⇒ 形状被改坏了也看不出来 ⇒ 「常驻名存实亡」。
#
# ⚠⚠ 本段**只上报, 不纠正** —— 纠正(卸载重载)与本脚本的硬约束冲突:
#   本脚本代码里不许出现任何卸载动作(批量卸载会连带卸载 LM Link 对端 y7000p 的模型,
#   实测输出 "Unloading \"google/gemma-4-12b-qat\" on xia-y7000p")。
#   ⇒ ⇒ 纠正权留给**策略表的读取层**(local-ops 的 lms-resident / aictl —— 它们按同一份
#   `config/lms_identifiers.toml` 做 reconcile), 本脚本负责「在位 + 形状可见」。
#   ⇒ ⇒ 巡检口径: grep event=shape_drift ~/.local/share/fleet-ops/lmstudio-resident-guard.log
#
# 返回码: 0 = 形状与 SSOT 一致(或读不到形状, 不判漂移); 1 = 形状漂移。
shape_check() {
  local id="$1" key="$2" index="$3" shape="$4" exp_ctx="$5"
  local exp_par exp_ttl obs_ctx obs_par obs_ttl drift=""
  local have_par=0 have_ttl=0 want_ms=""

  if conf_has "MODEL_${index}_PARALLEL"; then
    exp_par="$(conf_get_raw "MODEL_${index}_PARALLEL" 2>/dev/null || true)"
    have_par=1
  else
    exp_par="unknown"
  fi
  if conf_has "MODEL_${index}_TTL"; then
    exp_ttl="$(conf_get_raw "MODEL_${index}_TTL" 2>/dev/null || true)"
    have_ttl=1
  else
    exp_ttl="unknown"
  fi

  obs_ctx="$(printf '%s\n' "$shape" | sed -n 's/.*ctx=\([^ ]*\).*/\1/p')"
  obs_par="$(printf '%s\n' "$shape" | sed -n 's/.*parallel=\([^ ]*\).*/\1/p')"
  obs_ttl="$(printf '%s\n' "$shape" | sed -n 's/.*ttl=\([^ ]*\).*/\1/p')"
  [ -n "$obs_ctx" ] || obs_ctx="unknown"
  [ -n "$obs_par" ] || obs_par="unknown"
  [ -n "$obs_ttl" ] || obs_ttl="unknown"

  if [ "$obs_ctx" != "unknown" ] && [ "$exp_ctx" != "unknown" ] && [ "$obs_ctx" != "$exp_ctx" ]; then
    drift="ctx"
  fi
  if [ "$have_par" -eq 1 ] && [ "$exp_par" != "unknown" ] && [ "$obs_par" != "unknown" ] && [ "$obs_par" != "$exp_par" ]; then
    drift="$drift parallel"
  fi
  if [ "$have_ttl" -eq 1 ] && [ "$obs_ttl" != "unknown" ]; then
    if [ -z "$exp_ttl" ]; then
      # ⚠ 空值 = 常驻(策略里 ttl 缺省 ⇒ 不传 --ttl)⇒ 期望 ttlMs 为 null。
      [ "$obs_ttl" = "resident" ] || drift="$drift ttl"
    else
      case "$exp_ttl" in
        ''|*[!0-9]*) : ;;
        *) want_ms=$((exp_ttl * 1000)) ;;
      esac
      if [ -n "$want_ms" ] && [ "$obs_ttl" != "$want_ms" ]; then
        drift="$drift ttl"
      fi
    fi
  fi

  if [ -n "$drift" ]; then
    log WARN "event=shape_drift identifier=$id key=$key index=$index drift=$drift expected_ctx=$exp_ctx observed_ctx=$obs_ctx expected_parallel=$exp_par observed_parallel=$obs_par expected_ttl=${exp_ttl:-resident} observed_ttl=$obs_ttl"
    return 1
  fi
  log INFO "event=shape_ok identifier=$id key=$key index=$index ctx=$obs_ctx parallel=$obs_par ttl=$obs_ttl"
  return 0
}

# ---------------- 载入冷却(防止反复硬塞) ----------------

state_last_load() {
  local key="$1" val=""
  [ -f "$GUARD_STATE" ] || return 1
  val="$(sed -n "s/^${key}=//p" "$GUARD_STATE" 2>/dev/null | tail -n 1)"
  case "$val" in ''|*[!0-9]*) return 1 ;; esac
  printf '%s\n' "$val"
}

state_set_last_load() {
  local key="$1" val="$2" tmp
  mkdir -p "$(dirname "$GUARD_STATE")" 2>/dev/null || true
  tmp="$GUARD_STATE.tmp.$$"
  if [ -f "$GUARD_STATE" ]; then
    grep -v "^${key}=" "$GUARD_STATE" > "$tmp" 2>/dev/null || true
  else
    : > "$tmp" 2>/dev/null || true
  fi
  printf '%s=%s\n' "$key" "$val" >> "$tmp" 2>/dev/null || true
  mv -f "$tmp" "$GUARD_STATE" 2>/dev/null || true
}

in_cooldown() {
  local key="$1" last now
  last="$(state_last_load "$key" 2>/dev/null || true)"
  case "$last" in ''|*[!0-9]*) return 1 ;; esac
  now="$(date +%s 2>/dev/null || true)"
  case "$now" in ''|*[!0-9]*) return 1 ;; esac
  [ $((now - last)) -lt "$GUARD_RELOAD_COOLDOWN" ]
}

# ---------------- 主流程 ----------------

main() {
  local lms model_count i key id ctx need avail total rc out st shape
  local resident=0 loaded=0 skipped=0 failed=0 drifted=0
  local require_local cooldown

  mkdir -p "$(dirname "$GUARD_LOG")" "$(dirname "$GUARD_LOCK")" "$(dirname "$GUARD_STATE")" 2>/dev/null || true

  if ! acquire_lock; then
    log INFO "event=lock_busy path=$GUARD_LOCK"
    return 0
  fi
  trap 'release_lock' EXIT

  if [ ! -f "$GUARD_CONF" ]; then
    log ERROR "event=conf_missing path=$GUARD_CONF"
    return 1
  fi
  lms="$(resolve_lms)" || lms=""
  if [ -z "$lms" ]; then
    log ERROR "event=lms_missing path=$GUARD_LMS"
    return 1
  fi
  model_count="$(conf_get MODEL_COUNT 2>/dev/null || true)"
  case "$model_count" in ''|*[!0-9]*)
    log ERROR "event=conf_bad_model_count value=$model_count path=$GUARD_CONF"
    return 1
  ;; esac
  require_local="$(conf_get RESIDENT_REQUIRE_LOCAL 2>/dev/null || true)"
  case "$require_local" in ''|*[!0-9]*) require_local=1 ;; esac
  cooldown="$(conf_get RESIDENT_RELOAD_COOLDOWN 2>/dev/null || true)"
  case "$cooldown" in ''|*[!0-9]*) cooldown="$GUARD_RELOAD_COOLDOWN" ;; esac

  if ! fetch_lms_ps "$lms"; then
    log ERROR "event=lms_ps_failed path=$lms"
    return 1
  fi

  total="$(mem_total_mb)"
  avail="$(mem_available_mb)"
  log INFO "event=begin models=$model_count mem_total_mb=$total mem_available_mb=$avail require_local=$require_local"

  # 顺序就是 SSOT 里的 MODEL_<序号> 升序: qwen -> gemma -> glm-ocr, 不可反。
  for (( i = 1; i <= model_count; i++ )); do
    key="$(conf_get "MODEL_${i}_KEY" 2>/dev/null || true)"
    id="$(conf_get "MODEL_${i}_IDENTIFIER" 2>/dev/null || true)"
    ctx="$(conf_get "MODEL_${i}_CONTEXT" 2>/dev/null || true)"
    need="$(conf_get "MODEL_${i}_MIN_FREE_MB" 2>/dev/null || true)"
    case "$need" in ''|*[!0-9]*) need=0 ;; esac
    if [ "$need" -lt "$GUARD_MIN_FREE_MB" ]; then
      need="$GUARD_MIN_FREE_MB"
    fi
    if [ -z "$key" ] || [ -z "$id" ] || [ -z "$ctx" ]; then
      log ERROR "event=conf_bad_entry index=$i path=$GUARD_CONF"
      failed=$((failed + 1))
      break
    fi

    shape="$(instance_shape "$id")"
    resident_state "$id" "$shape"
    st=$?
    if [ "$st" -eq 0 ]; then
      resident=$((resident + 1))
      if ! shape_check "$id" "$key" "$i" "$shape" "$ctx"; then
        drifted=$((drifted + 1))
      fi
      log INFO "event=resident identifier=$id key=$key index=$i"
      continue
    fi
    if [ "$st" -eq 2 ]; then
      # 对端 peer 提供了同名 id: 路由不会静默回落, 但本地副本缺失, 仍要补载。
      log WARN "event=peer_only identifier=$id key=$key index=$i require_local=$require_local"
      if [ "$require_local" -eq 0 ]; then
        resident=$((resident + 1))
        continue
      fi
    fi

    # 内存闸门: 可用内存不足就跳过本轮(并停下整条链, 保住载入顺序)。
    avail="$(mem_available_mb)"
    if [ "$avail" -lt "$need" ]; then
      log WARN "event=skip_low_memory identifier=$id key=$key index=$i mem_available_mb=$avail mem_required_mb=$need mem_total_mb=$total"
      skipped=$((skipped + 1))
      break
    fi

    if in_cooldown "load_${id}"; then
      log WARN "event=cooldown_skip identifier=$id key=$key index=$i cooldown_s=$cooldown"
      skipped=$((skipped + 1))
      break
    fi

    log INFO "event=load_start identifier=$id key=$key context=$ctx index=$i"
    out="$("$lms" load "$key" --identifier "$id" -c "$ctx" -y 2>&1)"
    rc=$?
    state_set_last_load "load_${id}" "$(date +%s 2>/dev/null || echo 0)"
    if [ "$rc" -eq 0 ]; then
      loaded=$((loaded + 1))
      log INFO "event=load_ok identifier=$id key=$key context=$ctx rc=0"
    else
      failed=$((failed + 1))
      log ERROR "event=load_failed identifier=$id key=$key context=$ctx rc=$rc"
      printf '%s\n' "$out" | while IFS= read -r line; do
        if [ -n "$line" ]; then
          log ERROR "event=lms_output identifier=$id detail=$line"
        fi
      done
      break
    fi
  done

  log INFO "event=summary resident=$resident loaded=$loaded skipped=$skipped failed=$failed drifted=$drifted"
  if [ "$failed" -gt 0 ]; then
    return 1
  fi
  return 0
}

main "$@"
