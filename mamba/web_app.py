"""Веб-интерфейс для автоматизации Mamba: загрузка Telegram-сессий,
регистрация аккаунтов, статистика и логи лайкинга.

Отдельное Flask-приложение (не трогает app.py Twinby). Запуск:
    python web_app.py
по умолчанию слушает http://127.0.0.1:5050 (порт можно сменить переменной PORT).
"""
import asyncio
import json
import os
import sys
import threading
import time
import uuid
from pathlib import Path

from flask import Flask, jsonify, render_template_string, request

import autopilot_actions
import register_and_verify
from mamba_actions import MambaAccount

BASE_DIR = Path(__file__).parent
ACCOUNTS_FILE = BASE_DIR / "accounts.json"
LIKES_LOG_FILE = BASE_DIR / "likes_log.json"
SESSIONS_DIR = BASE_DIR / "tg_sessions"
SESSIONS_POOL_FILE = BASE_DIR / "tg_sessions_pool.json"
SESSIONS_DIR.mkdir(exist_ok=True)

_load_json = autopilot_actions._load_json
_save_json = autopilot_actions._save_json

app = Flask(__name__)


# ---------- thread-aware лог: у каждой фоновой джобы (регистрация / лайкинг) -------
# свой поток, и print() в нём должен попадать только в её собственный job["log"],
# а не смешиваться с логом другой одновременно запущенной джобы.
_log_tls = threading.local()
_real_stdout = sys.stdout


class _ThreadAwareStdout:
    def write(self, s):
        job = getattr(_log_tls, "job", None)
        if job is not None:
            acc = getattr(_log_tls, "acc", "") + s
            while "\n" in acc:
                line, acc = acc.split("\n", 1)
                if line.strip():
                    job["log"].append(line)
            _log_tls.acc = acc
        _real_stdout.write(s)

    def flush(self):
        _real_stdout.flush()


sys.stdout = _ThreadAwareStdout()


def _bind_job_log(job):
    _log_tls.job = job
    _log_tls.acc = ""


# ---------------------------- пул Telegram-сессий ----------------------------------
_pool_lock = threading.Lock()


def _load_pool():
    return _load_json(SESSIONS_POOL_FILE, {})


def _save_pool(pool):
    _save_json(SESSIONS_POOL_FILE, pool)


def _pick_free_session():
    with _pool_lock:
        pool = _load_pool()
        for fname, info in pool.items():
            if not info.get("used"):
                info["used"] = True
                info["used_at"] = time.time()
                _save_pool(pool)
                return fname
        return None


def _release_session(fname, profile_id=None, ok=None):
    with _pool_lock:
        pool = _load_pool()
        info = pool.get(fname)
        if info is not None:
            info["used_for"] = profile_id
            info["verify_ok"] = ok
            _save_pool(pool)


@app.route("/api/sessions/upload", methods=["POST"])
def api_sessions_upload():
    files = request.files.getlist("files")
    if not files:
        return jsonify(ok=False, error="нет файлов")
    with _pool_lock:
        pool = _load_pool()
        saved = []
        for f in files:
            name = Path(f.filename).name
            if not name.endswith(".session"):
                continue
            f.save(SESSIONS_DIR / name)
            pool.setdefault(name, {"used": False})
            saved.append(name)
        _save_pool(pool)
    return jsonify(ok=True, saved=saved)


@app.route("/api/sessions", methods=["GET"])
def api_sessions_list():
    pool = _load_pool()
    items = [{"name": k, **v} for k, v in pool.items()]
    items.sort(key=lambda x: x["name"])
    return jsonify(ok=True, sessions=items,
                   free=sum(1 for i in items if not i.get("used")))


# ------------------------------- регистрация ----------------------------------------
REG_JOB = {"running": False, "log": [], "id": ""}
REG_LOCK = threading.Lock()


def _run_registration():
    job = REG_JOB
    _bind_job_log(job)
    session_name = None
    try:
        session_name = _pick_free_session()
        if not session_name:
            print("[!] Нет свободных Telegram-сессий — загрузите .session файл")
            return
        session_path = str(SESSIONS_DIR / session_name[:-len(".session")])

        record, deeplink = register_and_verify.register_only(use_proxy=True)
        print(f"[+] Зарегистрирован {record['profile_id']} ({record.get('name')})")
        register_and_verify._save_record(record)

        if not deeplink:
            print("[!] deeplink не получен — регистрация прошла, но без верификации")
            return

        ok = asyncio.run(register_and_verify.send_deeplink_to_bot(deeplink, tg_session=session_path))
        record["telegram_verified"] = bool(ok)
        register_and_verify._save_record(record)
        print(f"[{'+' if ok else '!'}] Telegram verified: {ok}")
        _release_session(session_name, record["profile_id"], ok)
    except Exception as e:
        print(f"[!] Ошибка регистрации: {e}")
        if session_name:
            _release_session(session_name, None, False)
    finally:
        with REG_LOCK:
            job["running"] = False


@app.route("/api/register", methods=["POST"])
def api_register():
    with REG_LOCK:
        if REG_JOB["running"]:
            return jsonify(ok=False, error="регистрация уже идёт")
        REG_JOB["running"] = True
        REG_JOB["log"] = []
        REG_JOB["id"] = uuid.uuid4().hex
    threading.Thread(target=_run_registration, daemon=True).start()
    return jsonify(ok=True, job_id=REG_JOB["id"])


@app.route("/api/register/status", methods=["GET"])
def api_register_status():
    with REG_LOCK:
        return jsonify(ok=True, running=REG_JOB["running"], log=list(REG_JOB["log"]), job_id=REG_JOB["id"])


# -------------------------------- лайкинг ---------------------------------------------
LIKE_JOBS = {}
LIKE_JOBS_LOCK = threading.Lock()


def _run_like_job(job, acc, max_likes, age_from, age_to, gender):
    _bind_job_log(job)
    try:
        autopilot_actions.run_account(acc, max_likes=max_likes, age_from=age_from, age_to=age_to,
                                      gender=gender, stop_event=job["stop_event"])
    except Exception as e:
        print(f"[!] Ошибка: {e}")
    finally:
        with LIKE_JOBS_LOCK:
            job["running"] = False


@app.route("/api/like/start", methods=["POST"])
def api_like_start():
    data = request.get_json(force=True) or {}
    pid = str(data.get("profile_id") or "")
    accounts = _load_json(ACCOUNTS_FILE, {})
    acc = accounts.get(pid)
    if not acc:
        return jsonify(ok=False, error="аккаунт не найден")
    if not acc.get("telegram_verified"):
        return jsonify(ok=False, error="аккаунт не верифицирован через Telegram")
    with LIKE_JOBS_LOCK:
        existing = LIKE_JOBS.get(pid)
        if existing and existing.get("running"):
            return jsonify(ok=False, error="этот аккаунт уже лайкает")
        job = {"id": uuid.uuid4().hex, "running": True, "log": [], "stop_event": threading.Event()}
        LIKE_JOBS[pid] = job
    th = threading.Thread(target=_run_like_job, args=(
        job, acc, int(data.get("max_likes") or 50), int(data.get("age_from") or 18),
        int(data.get("age_to") or 45), data.get("gender") or "M"), daemon=True)
    th.start()
    return jsonify(ok=True, job_id=job["id"])


@app.route("/api/like/stop", methods=["POST"])
def api_like_stop():
    data = request.get_json(force=True) or {}
    pid = str(data.get("profile_id") or "")
    with LIKE_JOBS_LOCK:
        job = LIKE_JOBS.get(pid)
        if job:
            job["stop_event"].set()
    return jsonify(ok=True)


@app.route("/api/like/status", methods=["GET"])
def api_like_status():
    pid = str(request.args.get("profile_id") or "")
    with LIKE_JOBS_LOCK:
        job = LIKE_JOBS.get(pid)
        if not job:
            return jsonify(ok=True, running=False, log=[])
        return jsonify(ok=True, running=job["running"], log=list(job["log"][-400:]), job_id=job["id"])


# -------------------------------- аккаунты + статистика --------------------------------
@app.route("/api/accounts", methods=["GET"])
def api_accounts():
    accounts = _load_json(ACCOUNTS_FILE, {})
    likes_log = _load_json(LIKES_LOG_FILE, {})
    out = []
    with LIKE_JOBS_LOCK:
        running_ids = {pid for pid, j in LIKE_JOBS.items() if j.get("running")}
    for pid, acc in accounts.items():
        if not acc.get("auth_secret"):
            continue  # заглушка (например from_session) — не настоящий Mamba-аккаунт
        out.append({
            "profile_id": pid,
            "name": acc.get("name"),
            "login": acc.get("login"),
            "telegram_verified": bool(acc.get("telegram_verified")),
            "registered_at": acc.get("registered_at"),
            "likes": len(likes_log.get(pid, [])),
            "running": pid in running_ids,
        })
    out.sort(key=lambda a: a.get("registered_at") or "", reverse=True)
    return jsonify(ok=True, accounts=out, total_accounts=len(out),
                   verified_count=sum(1 for a in out if a["telegram_verified"]),
                   total_likes=sum(a["likes"] for a in out))


@app.route("/api/accounts/<pid>/location", methods=["GET"])
def api_account_location(pid):
    accounts = _load_json(ACCOUNTS_FILE, {})
    acc = accounts.get(pid)
    if not acc:
        return jsonify(ok=False, error="аккаунт не найден")
    m = MambaAccount(acc)
    try:
        loc = m.get_location_current()
        limits = m.get_limits()
        return jsonify(ok=True, location=loc, limits=limits)
    except Exception as e:
        return jsonify(ok=False, error=str(e))
    finally:
        m.close()


# ------------------------------------- страница -----------------------------------------
PAGE = """
<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Mamba — панель</title>
<style>
  :root {
    color-scheme: dark;
    --bg: #0c0c10; --surface: #121217; --field: #16161c; --line: #27272f;
    --ink: #f1ece0; --muted: #9b968b; --accent: #a6ceba; --danger: #ffacac; --warn: #eccd8d;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; background: var(--bg); color: var(--ink);
    font: 14px/1.5 -apple-system, "Segoe UI", sans-serif; padding: 24px;
  }
  h1 { font-size: 20px; margin: 0 0 4px; }
  h2 { font-size: 15px; margin: 0 0 12px; color: var(--muted); font-weight: 600; }
  .sub { color: var(--muted); margin-bottom: 24px; }
  .grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 24px; }
  .stat { background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: 14px 16px; }
  .stat .n { font-size: 24px; font-weight: 700; }
  .stat .l { color: var(--muted); font-size: 12px; }
  .card { background: var(--surface); border: 1px solid var(--line); border-radius: 12px; padding: 18px; margin-bottom: 18px; }
  .row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
  input[type=text], input[type=number], select {
    background: var(--field); border: 1px solid var(--line); color: var(--ink);
    border-radius: 7px; padding: 7px 10px; font-size: 13px;
  }
  input[type=number] { width: 70px; }
  label { color: var(--muted); font-size: 12px; margin-right: 4px; }
  button {
    background: var(--ink); color: #15151a; border: none; border-radius: 7px;
    padding: 7px 14px; font-size: 13px; font-weight: 600; cursor: pointer;
  }
  button.secondary { background: var(--field); color: var(--ink); border: 1px solid var(--line); }
  button.danger { background: var(--danger); color: #3a0d0d; }
  button:disabled { opacity: .45; cursor: default; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--line); }
  th { color: var(--muted); font-weight: 500; font-size: 12px; }
  .badge { padding: 2px 8px; border-radius: 20px; font-size: 11px; font-weight: 600; }
  .badge.ok { background: rgba(166,206,186,.18); color: var(--accent); }
  .badge.no { background: rgba(255,172,172,.15); color: var(--danger); }
  .badge.run { background: rgba(236,205,141,.18); color: var(--warn); }
  .log {
    background: #08080a; border: 1px solid var(--line); border-radius: 8px; padding: 10px 12px;
    font: 12px/1.5 "SF Mono", Consolas, monospace; max-height: 260px; overflow-y: auto;
    white-space: pre-wrap; margin-top: 10px; color: #c9c4b6;
  }
  .drop {
    border: 1px dashed var(--line); border-radius: 8px; padding: 16px; text-align: center;
    color: var(--muted); cursor: pointer; font-size: 13px;
  }
  .drop.over { border-color: var(--accent); color: var(--accent); }
  .muted { color: var(--muted); }
</style>
</head>
<body>
  <h1>Mamba — панель управления</h1>
  <div class="sub">Регистрация аккаунтов, Telegram-верификация, лайкинг и статистика</div>

  <div class="grid" id="stats">
    <div class="stat"><div class="n" id="stAccounts">—</div><div class="l">аккаунтов</div></div>
    <div class="stat"><div class="n" id="stVerified">—</div><div class="l">verified</div></div>
    <div class="stat"><div class="n" id="stLikes">—</div><div class="l">лайков всего</div></div>
    <div class="stat"><div class="n" id="stFreeSessions">—</div><div class="l">свободных TG-сессий</div></div>
  </div>

  <div class="card">
    <h2>Telegram-сессии</h2>
    <div class="drop" id="drop">Перетащи .session файлы сюда, или нажми, чтобы выбрать</div>
    <input type="file" id="fileInput" multiple accept=".session" style="display:none">
    <div id="sessionsList" class="muted" style="margin-top:10px; font-size:12px;"></div>
  </div>

  <div class="card">
    <h2>Регистрация</h2>
    <div class="row">
      <button id="btnRegister" onclick="startRegister()">Зарегистрировать аккаунт</button>
      <span class="muted" id="regHint"></span>
    </div>
    <div class="log" id="regLog" style="display:none"></div>
  </div>

  <div class="card">
    <h2>Параметры лайкинга (применяются при нажатии «Лайкать»)</h2>
    <div class="row">
      <label>лимит</label><input type="number" id="pMax" value="50">
      <label>возраст от</label><input type="number" id="pAgeFrom" value="18">
      <label>до</label><input type="number" id="pAgeTo" value="45">
      <label>пол</label>
      <select id="pGender"><option value="M">мужчины</option><option value="F">женщины</option></select>
    </div>
  </div>

  <div class="card">
    <h2>Аккаунты</h2>
    <table>
      <thead><tr><th>ID</th><th>Имя</th><th>Verified</th><th>Лайков</th><th></th></tr></thead>
      <tbody id="accRows"></tbody>
    </table>
    <div class="log" id="likeLog" style="display:none"></div>
  </div>

<script>
let regPollTimer = null;
let likePollTimer = null;
let activeLikePid = null;

async function j(url, opts) {
  const r = await fetch(url, opts);
  return r.json();
}

function esc(s) { return (s ?? "").toString().replace(/[&<>]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;"}[c])); }

async function refreshSessions() {
  const d = await j("/api/sessions");
  document.getElementById("stFreeSessions").textContent = d.free;
  document.getElementById("sessionsList").innerHTML = d.sessions.length
    ? d.sessions.map(s => `${esc(s.name)} — ${s.used ? "использована" : "свободна"}`).join("<br>")
    : "сессий нет";
}

async function refreshAccounts() {
  const d = await j("/api/accounts");
  document.getElementById("stAccounts").textContent = d.total_accounts;
  document.getElementById("stVerified").textContent = d.verified_count;
  document.getElementById("stLikes").textContent = d.total_likes;
  const rows = d.accounts.map(a => `
    <tr>
      <td>${esc(a.profile_id)}</td>
      <td>${esc(a.name)}</td>
      <td>${a.telegram_verified ? '<span class="badge ok">verified</span>' : '<span class="badge no">нет</span>'}</td>
      <td>${a.likes}</td>
      <td>
        ${a.running
          ? `<span class="badge run">лайкает</span> <button class="danger" onclick="stopLike('${a.profile_id}')">Стоп</button>`
          : `<button class="secondary" onclick="startLike('${a.profile_id}')" ${a.telegram_verified ? '' : 'disabled'}>Лайкать</button>`}
        <button class="secondary" onclick="showLog('${a.profile_id}')">Логи</button>
      </td>
    </tr>`).join("");
  document.getElementById("accRows").innerHTML = rows || '<tr><td colspan="5" class="muted">аккаунтов пока нет</td></tr>';
}

async function startRegister() {
  const btn = document.getElementById("btnRegister");
  const r = await j("/api/register", {method: "POST"});
  if (!r.ok) { document.getElementById("regHint").textContent = r.error; return; }
  btn.disabled = true;
  document.getElementById("regLog").style.display = "block";
  document.getElementById("regHint").textContent = "";
  pollRegister();
}

function pollRegister() {
  clearInterval(regPollTimer);
  regPollTimer = setInterval(async () => {
    const d = await j("/api/register/status");
    const box = document.getElementById("regLog");
    box.textContent = d.log.join("\\n");
    box.scrollTop = box.scrollHeight;
    if (!d.running) {
      clearInterval(regPollTimer);
      document.getElementById("btnRegister").disabled = false;
      refreshAccounts();
      refreshSessions();
    }
  }, 1500);
}

async function startLike(pid) {
  const body = {
    profile_id: pid,
    max_likes: +document.getElementById("pMax").value,
    age_from: +document.getElementById("pAgeFrom").value,
    age_to: +document.getElementById("pAgeTo").value,
    gender: document.getElementById("pGender").value,
  };
  const r = await j("/api/like/start", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
  if (!r.ok) { alert(r.error); return; }
  showLog(pid);
  refreshAccounts();
}

async function stopLike(pid) {
  await j("/api/like/stop", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({profile_id: pid})});
  refreshAccounts();
}

function showLog(pid) {
  activeLikePid = pid;
  document.getElementById("likeLog").style.display = "block";
  pollLike();
}

function pollLike() {
  clearInterval(likePollTimer);
  likePollTimer = setInterval(async () => {
    if (!activeLikePid) return;
    const d = await j("/api/like/status?profile_id=" + encodeURIComponent(activeLikePid));
    const box = document.getElementById("likeLog");
    box.textContent = d.log.join("\\n");
    box.scrollTop = box.scrollHeight;
    if (!d.running) refreshAccounts();
  }, 1500);
}

const drop = document.getElementById("drop");
const fileInput = document.getElementById("fileInput");
drop.onclick = () => fileInput.click();
drop.ondragover = e => { e.preventDefault(); drop.classList.add("over"); };
drop.ondragleave = () => drop.classList.remove("over");
drop.ondrop = e => { e.preventDefault(); drop.classList.remove("over"); uploadSessions(e.dataTransfer.files); };
fileInput.onchange = () => uploadSessions(fileInput.files);

async function uploadSessions(files) {
  const fd = new FormData();
  for (const f of files) fd.append("files", f);
  const r = await j("/api/sessions/upload", {method: "POST", body: fd});
  if (!r.ok) alert(r.error);
  refreshSessions();
}

refreshSessions();
refreshAccounts();
setInterval(refreshAccounts, 5000);
</script>
</body>
</html>
"""


@app.route("/", methods=["GET"])
def index():
    return render_template_string(PAGE)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5050)), debug=False, threaded=True)
