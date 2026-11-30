from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import os
from pathlib import Path
import shutil
import time
from typing import Literal

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

from src.agent import (
    BASE_DIR,
    DEFAULT_OUTPUT_DIR,
    export_from_sqlite,
    load_env_file,
    load_profile,
    run_job_search,
    save_profile,
)
from src.auto_apply_worker import AutoApplyWorker
from src.background_worker import BackgroundCrawlerDaemon
from src.company_registry import (
    DEFAULT_COMPANIES_CSV,
    merge_companies_into_registry,
    parse_uploaded_company_file,
)
from src.database import DEFAULT_DB_PATH, JobDatabase
from src.excel_exporter import export_hr_contacts_to_excel
from src.hirist_session_worker import HiristSessionWorker
from src.hr_database import DEFAULT_HR_DB_PATH, HRDatabase
from src.models import CompanyEntry, SearchCriteria
from src.naukri_session_worker import NaukriSessionWorker
from src.resume_parser import parse_resume

load_env_file()

IST = timezone(timedelta(hours=5, minutes=30))

db = JobDatabase(DEFAULT_DB_PATH)
hr_db = HRDatabase(DEFAULT_HR_DB_PATH)
daemon = BackgroundCrawlerDaemon(
    db=db,
    batch_size=int(os.getenv("DAEMON_BATCH_SIZE", "25") or 25),
    max_concurrency=int(os.getenv("DAEMON_MAX_CONCURRENCY", "25") or 25),
)
naukri_worker = NaukriSessionWorker(db=db, hr_db=hr_db, output_dir=DEFAULT_OUTPUT_DIR)
hirist_worker = HiristSessionWorker(db=db, hr_db=hr_db, output_dir=DEFAULT_OUTPUT_DIR)
auto_apply_worker = AutoApplyWorker(naukri_worker=naukri_worker, hirist_worker=hirist_worker, output_dir=DEFAULT_OUTPUT_DIR)

RESUME_DIR = BASE_DIR / "data" / "resumes"
RESUME_DIR.mkdir(parents=True, exist_ok=True)
SESSION_COOKIE_NAME = "ijha_session"


def _get_app_password() -> str:
    return os.getenv("APP_PASSWORD", "").strip()


def _session_token(password: str) -> str:
    secret = os.getenv("APP_SECRET", password).encode("utf-8")
    return hmac.new(secret, f"ijha:{password}".encode("utf-8"), hashlib.sha256).hexdigest()


def _is_authenticated(request: Request) -> bool:
    pwd = _get_app_password()
    if not pwd:
        return True
    token = request.cookies.get(SESSION_COOKIE_NAME, "")
    expected = _session_token(pwd)
    return bool(token) and hmac.compare_digest(token, expected)

_RUN_STATE: dict = {
    "running": False,
    "status": "Idle",
    "phase": "Idle",
    "percent": 0,
    "elapsed_seconds": 0.0,
    "started_at": 0.0,
    "companies_done": 0,
    "companies_total": 0,
    "jobs_found": 0,
    "source_counts": {},
    "logs": [],
    "last_result": None,
    "error": "",
}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    load_env_file()
    db.seed_from_csv(DEFAULT_COMPANIES_CSV)
    autostart = os.getenv("DAEMON_AUTOSTART", "true").strip().lower() not in {"0", "false", "no"}
    if autostart and db.get_state("daemon_paused", "false") != "true":
        daemon.start()
    else:
        daemon.state = "paused"
        daemon.activity = "Paused (click Resume to continue crawling)."
    try:
        yield
    finally:
        await auto_apply_worker.shutdown()
        await daemon.stop()
        await naukri_worker.shutdown()
        await hirist_worker.shutdown()


app = FastAPI(title="India Job Hunting Agent", version="2.2.0", lifespan=lifespan)


@app.middleware("http")
async def _optional_password_gate(request: Request, call_next):
    pwd = _get_app_password()
    if pwd:
        path = request.url.path
        if path not in {"/login", "/logout", "/healthz"} and not _is_authenticated(request):
            if path.startswith("/api/"):
                return JSONResponse({"detail": "Authentication required. Please log in."}, status_code=401)
            return RedirectResponse(url="/login", status_code=303)
    return await call_next(request)


class SearchRequest(BaseModel):
    keywords: str
    location: str = "India"
    experience_years: float = 0.0
    resume_skills: str = ""
    resume_path: str = ""
    max_companies: int = 5000
    min_score: float = 20.0
    include_naukri: bool = True
    include_linkedin: bool = True
    include_career_pages: bool = True
    include_aggregators: bool = True
    send_email: bool = False
    email_to: str = ""


class NaukriMobileRequest(BaseModel):
    mobile: str


class NaukriOtpRequest(BaseModel):
    otp: str


class NaukriCookiesRequest(BaseModel):
    cookies: str


class AutoApplyAnswerRequest(BaseModel):
    answers: dict[str, str | list[str]]


def _render_login_html(error_msg: str = "") -> str:
    err_html = (
        f'<div style="background:rgba(239,68,68,0.16);border:1px solid rgba(239,68,68,0.45);'
        f'color:#fca5a5;padding:10px 12px;border-radius:10px;margin-bottom:14px;font-size:0.86rem;">{error_msg}</div>'
        if error_msg
        else ""
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Login — India Job Hunting Agent</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center; padding: 18px;
      font-family: 'Inter', 'Segoe UI', system-ui, sans-serif;
      background: radial-gradient(circle at 20% 20%, rgba(56, 189, 248, 0.16), transparent 40%), #070b14;
      color: #f8fafc;
    }}
    .box {{
      width: 100%; max-width: 400px; background: rgba(17, 25, 43, 0.92);
      border: 1px solid rgba(148, 163, 184, 0.2); border-radius: 16px; padding: 26px 22px;
      box-shadow: 0 20px 50px rgba(0, 0, 0, 0.55);
    }}
    h1 {{ margin: 0 0 6px; font-size: 1.35rem; }}
    p {{ margin: 0 0 18px; color: #94a3b8; font-size: 0.88rem; }}
    input {{
      width: 100%; padding: 11px 13px; border-radius: 10px; border: 1px solid rgba(148,163,184,0.22);
      background: rgba(7,11,20,0.85); color: #f8fafc; font-size: 0.96rem; margin-bottom: 14px; outline: none;
    }}
    input:focus {{ border-color: #38bdf8; }}
    button {{
      width: 100%; padding: 11px 16px; border: none; border-radius: 10px; font-size: 0.95rem; font-weight: 600;
      color: #fff; background: linear-gradient(135deg, #0284c7, #4f46e5); cursor: pointer;
    }}
  </style>
</head>
<body>
  <form class="box" method="post" action="/login">
    <h1>India Job Hunting Agent</h1>
    <p>Enter your dashboard password to continue.</p>
    {err_html}
    <input type="password" name="password" placeholder="Dashboard Password" autofocus required />
    <button type="submit">Sign In</button>
  </form>
</body>
</html>"""


@app.get("/healthz")
async def healthz() -> JSONResponse:
    return JSONResponse({"status": "ok"})


@app.get("/login", response_class=HTMLResponse)
async def login_page() -> HTMLResponse:
    if not _get_app_password():
        return RedirectResponse(url="/", status_code=303)
    return HTMLResponse(_render_login_html())


@app.post("/login")
async def login_submit(password: str = Form(...)):
    expected = _get_app_password()
    if not expected:
        return RedirectResponse(url="/", status_code=303)
    if not hmac.compare_digest(password.strip(), expected):
        return HTMLResponse(_render_login_html("Incorrect password. Please try again."), status_code=401)
    resp = RedirectResponse(url="/", status_code=303)
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=_session_token(expected),
        httponly=True,
        samesite="lax",
        max_age=60 * 60 * 24 * 14,
    )
    return resp


@app.get("/logout")
async def logout() -> RedirectResponse:
    resp = RedirectResponse(url="/login", status_code=303)
    resp.delete_cookie(SESSION_COOKIE_NAME)
    return resp


@app.get("/", response_class=HTMLResponse)
async def dashboard() -> str:
    db.seed_from_csv(DEFAULT_COMPANIES_CSV)
    profile = load_profile()
    stats = db.get_stats()
    kw_str = ", ".join(profile.get("keywords", []))
    skills_str = ", ".join(profile.get("resume_skills", []))
    loc_str = profile.get("location", "Bengaluru, India")
    exp_val = profile.get("experience_years", 2.0)
    resume_path = profile.get("resume_path", "")
    email_to = profile.get("email_to", "")
    max_comp = profile.get("max_companies", 5000)
    naukri_checked = "checked" if profile.get("include_naukri", True) else ""
    logout_btn = (
        '<a class="badge" href="/logout" style="text-decoration:none;cursor:pointer;">Logout</a>'
        if _get_app_password()
        else ""
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>India Job Hunting Agent</title>
  <style>
    :root {{
      --bg: #070b14;
      --bg-soft: #0d1526;
      --card: rgba(17, 25, 43, 0.88);
      --card-solid: #11192b;
      --border: rgba(148, 163, 184, 0.16);
      --border-strong: rgba(56, 189, 248, 0.35);
      --text: #f8fafc;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --accent-2: #6366f1;
      --success: #22c55e;
      --warn: #f59e0b;
      --danger: #ef4444;
      --shadow: 0 18px 45px rgba(0, 0, 0, 0.45);
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: 'Inter', 'Segoe UI', system-ui, -apple-system, sans-serif;
      background:
        radial-gradient(circle at 15% 10%, rgba(56, 189, 248, 0.14), transparent 36%),
        radial-gradient(circle at 85% 15%, rgba(99, 102, 241, 0.14), transparent 40%),
        var(--bg);
      color: var(--text);
      line-height: 1.55;
      min-height: 100vh;
    }}
    @keyframes fadeUp {{
      from {{ opacity: 0; transform: translateY(12px); }}
      to {{ opacity: 1; transform: translateY(0); }}
    }}
    @keyframes slideInRight {{
      from {{ opacity: 0; transform: translateX(34px) scale(0.97); }}
      to {{ opacity: 1; transform: translateX(0) scale(1); }}
    }}
    @keyframes pulseDot {{
      0%, 100% {{ transform: scale(1); opacity: 1; }}
      50% {{ transform: scale(1.45); opacity: 0.45; }}
    }}
    @keyframes spin {{
      to {{ transform: rotate(360deg); }}
    }}
    @keyframes shimmer {{
      0% {{ background-position: -200% 0; }}
      100% {{ background-position: 200% 0; }}
    }}
    .container {{
      max-width: 1260px;
      margin: 0 auto;
      padding: 26px 20px 90px;
    }}
    header {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 14px;
      margin-bottom: 20px;
      animation: fadeUp 0.35s ease both;
    }}
    .brand h1 {{
      margin: 0;
      font-size: 1.75rem;
      letter-spacing: -0.02em;
      background: linear-gradient(90deg, #f8fafc, #7dd3fc);
      -webkit-background-clip: text;
      -webkit-text-fill-color: transparent;
    }}
    .brand small {{ color: var(--muted); font-size: 0.88rem; }}
    .header-badges {{ display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }}
    .badge {{
      display: inline-flex;
      align-items: center;
      gap: 7px;
      background: rgba(14, 165, 233, 0.14);
      border: 1px solid rgba(56, 189, 248, 0.28);
      color: #7dd3fc;
      padding: 5px 12px;
      border-radius: 999px;
      font-size: 0.8rem;
      font-weight: 600;
    }}
    .badge-running {{
      background: rgba(34, 197, 94, 0.15);
      border-color: rgba(34, 197, 94, 0.35);
      color: #86efac;
    }}
    .badge-paused {{
      background: rgba(245, 158, 11, 0.16);
      border-color: rgba(245, 158, 11, 0.38);
      color: #fde68a;
    }}
    .badge-stopped {{
      background: rgba(239, 68, 68, 0.16);
      border-color: rgba(239, 68, 68, 0.38);
      color: #fca5a5;
    }}
    .dot {{
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: currentColor;
      display: inline-block;
    }}
    .badge-running .dot {{ animation: pulseDot 1.4s infinite ease-in-out; }}
    .daemon-bar {{
      background: linear-gradient(135deg, rgba(23, 37, 84, 0.72), rgba(17, 25, 43, 0.92));
      backdrop-filter: blur(12px);
      border: 1px solid rgba(56, 189, 248, 0.25);
      border-radius: 16px;
      padding: 18px 22px;
      margin-bottom: 22px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 16px;
      box-shadow: var(--shadow);
      animation: fadeUp 0.4s ease both;
    }}
    .metric-strip {{
      display: flex;
      flex-wrap: wrap;
      gap: 12px;
      margin-top: 10px;
    }}
    .metric-chip {{
      background: rgba(7, 11, 20, 0.65);
      border: 1px solid var(--border);
      padding: 6px 12px;
      border-radius: 10px;
      font-size: 0.82rem;
      color: var(--muted);
    }}
    .metric-chip strong {{ color: var(--text); font-size: 0.92rem; margin-left: 4px; }}
    .grid {{
      display: grid;
      grid-template-columns: 1.2fr 0.8fr;
      gap: 20px;
      animation: fadeUp 0.48s ease both;
    }}
    @media (max-width: 920px) {{
      .grid {{ grid-template-columns: 1fr; }}
    }}
    .card {{
      background: var(--card);
      backdrop-filter: blur(12px);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 22px;
      box-shadow: var(--shadow);
      transition: border-color 0.2s ease, transform 0.2s ease;
    }}
    .card:hover {{ border-color: rgba(148, 163, 184, 0.28); }}
    .card h2 {{
      margin: 0 0 14px;
      font-size: 1.05rem;
      font-weight: 650;
      color: #e0f2fe;
      display: flex;
      align-items: center;
      gap: 8px;
    }}
    .step-num {{
      width: 24px;
      height: 24px;
      border-radius: 7px;
      background: linear-gradient(135deg, var(--accent), var(--accent-2));
      color: #070b14;
      font-size: 0.78rem;
      font-weight: 800;
      display: inline-flex;
      align-items: center;
      justify-content: center;
    }}
    label {{
      display: block;
      font-size: 0.82rem;
      color: var(--muted);
      margin-bottom: 5px;
      margin-top: 12px;
      font-weight: 500;
    }}
    input[type="text"], input[type="number"], input[type="email"], input[type="password"], input[type="tel"], select, textarea {{
      width: 100%;
      background: rgba(7, 11, 20, 0.78);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 10px 13px;
      font-size: 0.93rem;
      transition: border-color 0.18s ease, box-shadow 0.18s ease;
      outline: none;
    }}
    input:focus, textarea:focus {{
      border-color: var(--accent);
      box-shadow: 0 0 0 3px rgba(56, 189, 248, 0.15);
    }}
    input[type="file"] {{
      width: 100%;
      padding: 10px;
      background: rgba(7, 11, 20, 0.65);
      border: 1px dashed var(--border-strong);
      border-radius: 10px;
      color: var(--muted);
      font-size: 0.86rem;
      cursor: pointer;
    }}
    textarea {{ min-height: 68px; resize: vertical; }}
    .row {{
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 12px;
    }}
    .checks {{
      display: flex;
      flex-wrap: wrap;
      gap: 14px;
      margin-top: 14px;
      font-size: 0.88rem;
    }}
    .checks label {{
      display: flex;
      align-items: center;
      gap: 6px;
      margin: 0;
      color: var(--text);
      cursor: pointer;
    }}
    .btn {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 8px;
      border: 1px solid transparent;
      border-radius: 10px;
      padding: 10px 16px;
      font-size: 0.9rem;
      font-weight: 600;
      cursor: pointer;
      transition: transform 0.14s ease, box-shadow 0.18s ease, background 0.18s ease, opacity 0.15s ease;
      text-decoration: none;
    }}
    .btn:active:not(:disabled) {{ transform: translateY(1px) scale(0.99); }}
    .btn-primary {{
      background: linear-gradient(135deg, #0284c7, #4f46e5);
      color: #fff;
      box-shadow: 0 8px 20px rgba(37, 99, 235, 0.28);
    }}
    .btn-primary:hover:not(:disabled) {{ box-shadow: 0 10px 24px rgba(56, 189, 248, 0.35); transform: translateY(-1px); }}
    .btn-secondary {{
      background: rgba(30, 41, 59, 0.9);
      border-color: var(--border);
      color: var(--text);
    }}
    .btn-secondary:hover:not(:disabled) {{ background: rgba(51, 65, 85, 0.95); }}
    .btn-success {{
      background: linear-gradient(135deg, #16a34a, #0d9488);
      color: #fff;
    }}
    .btn-success:hover:not(:disabled) {{ transform: translateY(-1px); box-shadow: 0 8px 18px rgba(22, 163, 74, 0.28); }}
    .btn-warn {{
      background: rgba(180, 83, 9, 0.9);
      border-color: rgba(245, 158, 11, 0.35);
      color: #fff;
    }}
    .btn-warn:hover:not(:disabled) {{ background: #b45309; }}
    .btn:disabled {{ opacity: 0.48; cursor: not-allowed; }}
    .actions {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      margin-top: 16px;
    }}
    .pill-wrap {{
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      margin-top: 10px;
    }}
    .pill {{
      background: rgba(56, 189, 248, 0.1);
      border: 1px solid rgba(56, 189, 248, 0.28);
      color: #bae6fd;
      padding: 3px 10px;
      border-radius: 999px;
      font-size: 0.76rem;
      animation: fadeUp 0.22s ease both;
    }}
    .status-box {{
      margin-top: 14px;
      padding: 11px 14px;
      border-radius: 10px;
      background: rgba(7, 11, 20, 0.72);
      border: 1px solid var(--border);
      font-size: 0.87rem;
      color: #cbd5e1;
    }}
    .tabs-bar {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 12px;
      margin-bottom: 12px;
    }}
    .tabs {{
      display: inline-flex;
      background: rgba(7, 11, 20, 0.75);
      border: 1px solid var(--border);
      border-radius: 11px;
      padding: 4px;
      gap: 4px;
    }}
    .tab-btn {{
      border: none;
      background: transparent;
      color: var(--muted);
      padding: 8px 15px;
      border-radius: 8px;
      font-size: 0.88rem;
      font-weight: 600;
      cursor: pointer;
      transition: 0.16s ease;
    }}
    .tab-btn.active {{
      background: rgba(56, 189, 248, 0.18);
      color: #e0f2fe;
    }}
    table {{
      width: 100%;
      border-collapse: collapse;
      margin-top: 8px;
      font-size: 0.86rem;
    }}
    th, td {{
      text-align: left;
      padding: 11px 10px;
      border-bottom: 1px solid var(--border);
      vertical-align: top;
    }}
    th {{
      color: var(--muted);
      font-weight: 600;
      font-size: 0.78rem;
      text-transform: uppercase;
      letter-spacing: 0.04em;
    }}
    tbody tr {{ transition: background 0.14s ease; }}
    tbody tr:hover {{ background: rgba(56, 189, 248, 0.05); }}
    a.apply-link {{
      color: var(--accent);
      font-weight: 600;
      text-decoration: none;
    }}
    a.apply-link:hover {{ text-decoration: underline; }}

    /* Top-Right Detailed Progress & Notification Toast Stack */
    .toast-stack {{
      position: fixed;
      right: 22px;
      top: 20px;
      width: 425px;
      max-width: calc(100vw - 28px);
      z-index: 9999;
      display: flex;
      flex-direction: column;
      gap: 12px;
      pointer-events: none;
    }}
    .toast-card {{
      pointer-events: auto;
      background: rgba(15, 23, 42, 0.96);
      backdrop-filter: blur(16px);
      border: 1px solid rgba(56, 189, 248, 0.42);
      border-radius: 16px;
      padding: 16px 18px;
      box-shadow: 0 22px 50px rgba(0, 0, 0, 0.65);
      animation: slideInRight 0.28s cubic-bezier(0.16, 1, 0.3, 1) both;
    }}
    .toast-card.toast-done {{ border-color: rgba(34, 197, 94, 0.55); }}
    .toast-card.toast-error {{ border-color: rgba(239, 68, 68, 0.55); }}
    .toast-head {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
    }}
    .toast-title-wrap {{
      display: flex;
      align-items: center;
      gap: 10px;
      min-width: 0;
    }}
    .spinner {{
      width: 18px;
      height: 18px;
      border: 2.5px solid rgba(56, 189, 248, 0.25);
      border-top-color: #38bdf8;
      border-radius: 50%;
      animation: spin 0.75s linear infinite;
      flex-shrink: 0;
    }}
    .toast-close {{
      background: transparent;
      border: none;
      color: var(--muted);
      cursor: pointer;
      font-size: 1rem;
      padding: 2px 6px;
      border-radius: 6px;
    }}
    .toast-close:hover {{ background: rgba(148, 163, 184, 0.14); color: var(--text); }}
    .progress-track {{
      width: 100%;
      height: 8px;
      border-radius: 999px;
      background: rgba(148, 163, 184, 0.16);
      overflow: hidden;
      margin: 11px 0 8px;
    }}
    .progress-fill {{
      height: 100%;
      width: 0%;
      border-radius: 999px;
      background: linear-gradient(90deg, #0ea5e9, #6366f1, #38bdf8);
      background-size: 200% 100%;
      animation: shimmer 2s linear infinite;
      transition: width 0.28s ease;
    }}
    .progress-fill.done {{
      background: linear-gradient(90deg, #22c55e, #10b981);
      animation: none;
    }}
    .toast-meta {{
      display: flex;
      justify-content: space-between;
      font-size: 0.78rem;
      color: var(--muted);
      margin-bottom: 8px;
    }}
    .toast-sources {{
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      margin-bottom: 10px;
    }}
    .src-chip {{
      background: rgba(30, 41, 59, 0.85);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 3px 8px;
      font-size: 0.75rem;
      color: #cbd5e1;
    }}
    .src-chip strong {{ color: #7dd3fc; }}
    .toast-logs {{
      background: rgba(7, 11, 20, 0.78);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 8px 10px;
      max-height: 155px;
      overflow-y: auto;
      font-size: 0.77rem;
      display: flex;
      flex-direction: column;
      gap: 5px;
    }}
    .log-row {{
      display: flex;
      gap: 7px;
      align-items: flex-start;
      color: #cbd5e1;
    }}
    .log-time {{ color: #64748b; font-variant-numeric: tabular-nums; flex-shrink: 0; }}
    .mini-toast {{
      pointer-events: auto;
      background: rgba(15, 23, 42, 0.95);
      border: 1px solid rgba(56, 189, 248, 0.4);
      border-radius: 12px;
      padding: 11px 14px;
      font-size: 0.85rem;
      box-shadow: 0 14px 32px rgba(0,0,0,0.5);
      animation: slideInRight 0.25s ease both;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
    }}
    .naukri-auth-box {{
      margin-top: 12px;
      padding: 12px;
      border-radius: 12px;
      background: rgba(7, 11, 20, 0.58);
      border: 1px solid rgba(129, 140, 248, 0.25);
    }}
    .naukri-cred-grid {{
      display: grid;
      grid-template-columns: 1fr auto;
      gap: 8px;
      align-items: center;
    }}
    @media (max-width: 680px) {{
      .container {{ padding: 14px 12px 96px; }}
      .brand h1 {{ font-size: 1.38rem; }}
      .daemon-bar, .card {{ padding: 16px 14px; }}
      .row, .naukri-cred-grid {{ grid-template-columns: 1fr; }}
      .actions .btn, .naukri-actions .btn {{ width: 100%; }}
      .toast-stack {{ right: 10px; left: 10px; top: auto; bottom: 10px; width: auto; max-width: none; }}
    }}
  </style>
</head>
<body>
  <div class="container">
    <header>
      <div class="brand">
        <h1>India Job Hunting Agent</h1>
        <small>Continuous SQLite Career Crawler • Automatic Company Discovery • Freshest-First Excel</small>
      </div>
      <div class="header-badges">
        <span class="badge">India Region Only • ≤45 Days Fresh</span>
        <span class="badge" id="company-badge">{stats['total_companies']} Companies in SQLite</span>
        {logout_btn}
      </div>
    </header>

    <div class="daemon-bar">
      <div style="flex: 1; min-width: 280px;">
        <div style="display:flex; align-items:center; gap:10px; flex-wrap:wrap;">
          <strong style="font-size:1.02rem;">Background Career-Page Crawler &amp; Discovery</strong>
          <span class="badge badge-running" id="daemon-state-pill"><span class="dot"></span>RUNNING</span>
        </div>
        <div id="daemon-activity" style="margin-top:6px; font-size:0.88rem; color:#bae6fd;">Initializing...</div>
        <div class="metric-strip">
          <div class="metric-chip">Companies in DB<strong id="m-total-comp">{stats['total_companies']}</strong></div>
          <div class="metric-chip">Auto-Discovered<strong id="m-disc-comp">{stats['discovered_companies']}</strong></div>
          <div class="metric-chip">Crawled<strong id="m-crawled-comp">{stats['crawled_companies']}</strong></div>
          <div class="metric-chip">Jobs Indexed<strong id="m-total-jobs">{stats['total_jobs_indexed']}</strong></div>
          <div class="metric-chip">Matched<strong id="m-matched-jobs">{stats['matched_jobs_count']}</strong></div>
          <div class="metric-chip">Unmatched<strong id="m-unmatched-jobs">{stats['unmatched_jobs_count']}</strong></div>
        </div>
      </div>
      <div style="display:flex; gap:10px; flex-wrap:wrap;">
        <button class="btn btn-warn" id="pause-btn" onclick="pauseDaemon()">Pause Crawler</button>
        <button class="btn btn-success" id="resume-btn" onclick="resumeDaemon()">Resume Crawler</button>
      </div>
    </div>

    <div class="daemon-bar" style="background: linear-gradient(135deg, rgba(49, 46, 129, 0.45), rgba(17, 25, 43, 0.92)); border-color: rgba(129, 140, 248, 0.3);">
      <div style="flex: 1; min-width: 260px;">
        <div style="display:flex; align-items:center; gap:10px; flex-wrap:wrap;">
          <strong style="font-size:1.02rem;">Naukri.com Authenticated Background Search (Separate Excel)</strong>
          <span class="badge" id="naukri-mode-pill">HEADLESS</span>
          <span class="badge badge-paused" id="naukri-auth-pill">LOGIN REQUIRED</span>
          <span class="badge badge-stopped" id="naukri-run-pill">IDLE</span>
        </div>
        <div id="naukri-activity" style="margin-top:6px; font-size:0.88rem; color:#c7d2fe;">Step 1: Enter Mobile Number &amp; Send OTP (headless) or Import Cookies, Step 2: Verify OTP &amp; Start Search.</div>
        <div class="metric-strip">
          <div class="metric-chip">Pages<strong id="naukri-pages">0</strong></div>
          <div class="metric-chip">Collected<strong id="naukri-raw">0</strong></div>
          <div class="metric-chip">Matched<strong id="naukri-matched">0</strong></div>
          <div class="metric-chip">Unfiltered<strong id="naukri-unmatched">0</strong></div>
          <div class="metric-chip">HR Saved<strong id="naukri-hr">0</strong></div>
        </div>
        <div class="naukri-auth-box">
          <div class="naukri-cred-grid">
            <input type="tel" id="naukri-mobile" placeholder="10-digit Naukri Mobile Number (e.g. 9876543210)" inputmode="numeric" autocomplete="tel" />
            <button class="btn btn-primary" id="naukri-hl-btn" onclick="portalSendOtp('naukri')">Send OTP (Headless)</button>
          </div>
          <div id="naukri-otp-row" style="display:none; margin-top:8px; gap:8px; align-items:center; flex-wrap:wrap;">
            <input type="text" id="naukri-otp" placeholder="Enter Naukri OTP" inputmode="numeric" style="flex:1; min-width:160px;" />
            <button class="btn btn-success" id="naukri-otp-btn" onclick="portalSubmitOtp('naukri')">Verify OTP</button>
          </div>
          <details style="margin-top:9px;">
            <summary style="cursor:pointer; font-size:0.82rem; color:#93c5fd;">Or Import Naukri Browser Cookies (recommended if server IP hits CAPTCHA)</summary>
            <textarea id="naukri-cookies" placeholder='Paste JSON cookies array or "Cookie: nauk_at=...; ..." header from your logged-in Naukri browser' style="margin-top:8px; min-height:64px;"></textarea>
            <div style="margin-top:8px;">
              <button class="btn btn-secondary" onclick="portalImportCookies('naukri')">Import &amp; Verify Cookies</button>
            </div>
          </details>
        </div>
      </div>
      <div class="naukri-actions" style="display:flex; gap:8px; flex-wrap:wrap;">
        <button class="btn btn-secondary" id="naukri-desktop-btn" onclick="portalOpenLogin('naukri')">Open Desktop Browser Login</button>
        <button class="btn btn-secondary" onclick="portalTestAccess('naukri')">Test Account Access</button>
        <button class="btn btn-primary" id="naukri-start-btn" onclick="portalStartSearch('naukri')">Start Naukri Search</button>
        <button class="btn btn-warn" id="naukri-stop-btn" onclick="portalStopSearch('naukri')" disabled>Stop &amp; Export Naukri Excel</button>
        <a class="btn btn-success" id="naukri-dl-btn" href="/api/naukri/download-latest" style="display:none;">Download Naukri Excel</a>
        <a class="btn btn-secondary" href="/api/hr-contacts/download">Download HR List (.xlsx)</a>
      </div>
    </div>

    <div class="daemon-bar" style="background: linear-gradient(135deg, rgba(15, 118, 110, 0.36), rgba(17, 25, 43, 0.92)); border-color: rgba(45, 212, 191, 0.3);">
      <div style="flex: 1; min-width: 260px;">
        <div style="display:flex; align-items:center; gap:10px; flex-wrap:wrap;">
          <strong style="font-size:1.02rem;">Hirist.tech Authenticated Background Search (Separate Excel + DB)</strong>
          <span class="badge" id="hirist-mode-pill">HEADLESS</span>
          <span class="badge badge-paused" id="hirist-auth-pill">LOGIN REQUIRED</span>
          <span class="badge badge-stopped" id="hirist-run-pill">IDLE</span>
        </div>
        <div id="hirist-activity" style="margin-top:6px; font-size:0.88rem; color:#99f6e4;">Step 1: Enter Mobile Number &amp; Send OTP (headless) or Import Cookies, Step 2: Verify OTP &amp; Start Search.</div>
        <div class="metric-strip">
          <div class="metric-chip">Pages<strong id="hirist-pages">0</strong></div>
          <div class="metric-chip">Collected<strong id="hirist-raw">0</strong></div>
          <div class="metric-chip">Matched<strong id="hirist-matched">0</strong></div>
          <div class="metric-chip">Unmatched<strong id="hirist-unmatched">0</strong></div>
          <div class="metric-chip">HR Saved<strong id="hirist-hr">0</strong></div>
        </div>
        <div class="naukri-auth-box" style="border-color: rgba(45, 212, 191, 0.25);">
          <div class="naukri-cred-grid">
            <input type="tel" id="hirist-mobile" placeholder="10-digit Hirist Mobile Number (e.g. 9876543210)" inputmode="numeric" autocomplete="tel" />
            <button class="btn btn-primary" id="hirist-hl-btn" onclick="portalSendOtp('hirist')">Send OTP (Headless)</button>
          </div>
          <div id="hirist-otp-row" style="display:none; margin-top:8px; gap:8px; align-items:center; flex-wrap:wrap;">
            <input type="text" id="hirist-otp" placeholder="Enter Hirist OTP" inputmode="numeric" style="flex:1; min-width:160px;" />
            <button class="btn btn-success" id="hirist-otp-btn" onclick="portalSubmitOtp('hirist')">Verify OTP</button>
          </div>
          <details style="margin-top:9px;">
            <summary style="cursor:pointer; font-size:0.82rem; color:#5eead4;">Or Import Hirist Browser Cookies (recommended if server IP hits CAPTCHA)</summary>
            <textarea id="hirist-cookies" placeholder='Paste JSON cookies array or "Cookie: ..." header from your logged-in Hirist.tech browser' style="margin-top:8px; min-height:64px;"></textarea>
            <div style="margin-top:8px;">
              <button class="btn btn-secondary" onclick="portalImportCookies('hirist')">Import &amp; Verify Cookies</button>
            </div>
          </details>
        </div>
      </div>
      <div class="naukri-actions" style="display:flex; gap:8px; flex-wrap:wrap;">
        <button class="btn btn-secondary" id="hirist-desktop-btn" onclick="portalOpenLogin('hirist')">Open Desktop Browser Login</button>
        <button class="btn btn-secondary" onclick="portalTestAccess('hirist')">Test Account Access</button>
        <button class="btn btn-primary" id="hirist-start-btn" onclick="portalStartSearch('hirist')">Start Hirist Search</button>
        <button class="btn btn-warn" id="hirist-stop-btn" onclick="portalStopSearch('hirist')" disabled>Stop &amp; Export Hirist Excel</button>
        <a class="btn btn-success" id="hirist-dl-btn" href="/api/hirist/download-latest" style="display:none;">Download Hirist Excel</a>
      </div>
    </div>

    <div class="daemon-bar" style="background: linear-gradient(135deg, rgba(180, 83, 9, 0.28), rgba(17, 25, 43, 0.94)); border-color: rgba(251, 191, 36, 0.35);">
      <div style="flex: 1; min-width: 280px;">
        <div style="display:flex; align-items:center; gap:10px; flex-wrap:wrap;">
          <strong style="font-size:1.02rem;">Auto-Apply from Uploaded Excel (Naukri &amp; Hirist)</strong>
          <span class="badge badge-stopped" id="aa-state-pill">IDLE</span>
        </div>
        <div id="aa-activity" style="margin-top:6px; font-size:0.88rem; color:#fde68a;">Upload an Excel (.xlsx) or CSV containing Naukri / Hirist job URLs. If a job asks screening questions, you will be prompted right here.</div>
        <div class="metric-strip">
          <div class="metric-chip">Total<strong id="aa-total">0</strong></div>
          <div class="metric-chip">Applied<strong id="aa-applied">0</strong></div>
          <div class="metric-chip">Already Applied<strong id="aa-already">0</strong></div>
          <div class="metric-chip">Not Applied<strong id="aa-not-applied">0</strong></div>
          <div class="metric-chip">Pending<strong id="aa-pending">0</strong></div>
        </div>
        <div class="naukri-auth-box" style="border-color: rgba(251, 191, 36, 0.28);">
          <div class="naukri-cred-grid">
            <input type="file" id="aa-file" accept=".xlsx,.csv" />
            <button class="btn btn-primary" id="aa-start-btn" onclick="aaUploadAndStart()">Upload Excel &amp; Auto-Apply</button>
          </div>
          <div id="aa-qa-box" style="display:none; margin-top:12px; padding:12px; border-radius:10px; background:rgba(30, 41, 59, 0.92); border:1px solid rgba(56, 189, 248, 0.55);">
            <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; margin-bottom:8px;">
              <strong style="color:#7dd3fc;">Recruiter Question Required</strong>
              <span class="pill" id="aa-qa-job-meta"></span>
            </div>
            <div id="aa-qa-fields"></div>
            <div style="display:flex; gap:8px; margin-top:10px; flex-wrap:wrap;">
              <button class="btn btn-success" id="aa-qa-submit-btn" onclick="aaSubmitAnswer()">Submit Answer &amp; Continue</button>
              <button class="btn btn-warn" onclick="aaSkipJob()">Skip This Job</button>
            </div>
          </div>
        </div>
      </div>
      <div class="naukri-actions" style="display:flex; gap:8px; flex-wrap:wrap;">
        <button class="btn btn-warn" id="aa-stop-btn" onclick="aaStop()" disabled>Stop Auto-Apply</button>
        <a class="btn btn-success" id="aa-dl-btn" href="/api/auto-apply/download-latest" style="display:none;">Download Apply Status (.xlsx)</a>
      </div>
    </div>

    <div class="grid">
      <div class="card">
        <h2><span class="step-num">1</span> Search Criteria (Keywords, Location, Experience)</h2>
        <label for="keywords">Keywords / Target Roles (comma-separated)</label>
        <input type="text" id="keywords" value="{kw_str}" placeholder="e.g. Python, Backend Engineer, FastAPI, SDE-2" />

        <div class="row">
          <div>
            <label for="location">India Location</label>
            <input type="text" id="location" value="{loc_str}" placeholder="e.g. Gurugram, Bengaluru, Remote India" />
          </div>
          <div>
            <label for="experience">Experience (Years)</label>
            <input type="number" id="experience" step="0.5" min="0" max="40" value="{exp_val}" />
          </div>
        </div>

        <label for="resume_skills">Desired Key Skills (auto-extracted from resume, editable)</label>
        <textarea id="resume_skills" placeholder="Upload your resume on the right or type skills...">{skills_str}</textarea>
        <div class="pill-wrap" id="skill-pills"></div>

        <div class="row">
          <div>
            <label for="max_companies">Max Companies to Scan (up to 5000)</label>
            <input type="number" id="max_companies" min="1" max="5000" value="{max_comp}" />
          </div>
          <div>
            <label for="email_to">Morning Report Email (optional)</label>
            <input type="email" id="email_to" value="{email_to}" placeholder="you@gmail.com" />
          </div>
        </div>

        <div class="checks">
          <label><input type="checkbox" id="inc_careers" checked /> Career Pages (SQLite)</label>
          <label><input type="checkbox" id="inc_linkedin" checked /> LinkedIn India</label>
          <label><input type="checkbox" id="inc_aggs" checked /> Remote/India Boards</label>
          <label><input type="checkbox" id="inc_naukri" {naukri_checked} /> Naukri.com</label>
          <label><input type="checkbox" id="send_email" /> Email Excel After Run</label>
        </div>

        <div class="actions">
          <button class="btn btn-success" onclick="exportFromSqlite()">Instant Excel from SQLite DB</button>
          <button class="btn btn-primary" id="run-btn" onclick="startSearch()">Live Crawl + DB &amp; Create Excel</button>
          <button class="btn btn-secondary" onclick="saveProfileOnly()">Save Morning Profile</button>
          <a class="btn btn-secondary" id="download-btn" href="/api/download-latest" style="display:none;">Download Latest Excel (.xlsx)</a>
        </div>

        <div class="status-box" id="status-box">Ready. Live crawl progress will appear in the detailed toast on the top-right.</div>
      </div>

      <div class="card">
        <h2><span class="step-num">2</span> Resume Skills &amp; SQLite Company Registry</h2>
        <label for="resume_file">Upload Resume (PDF, DOCX, or TXT)</label>
        <input type="file" id="resume_file" accept=".pdf,.docx,.txt,.md" />
        <div class="actions" style="margin-top: 10px;">
          <button class="btn btn-secondary" onclick="uploadResume()">Extract Skills from Resume</button>
        </div>
        <small style="color: var(--muted); display:block; margin-top:8px;">Current resume: <span id="resume-path">{resume_path or 'None'}</span></small>

        <hr style="border-color: var(--border); margin: 18px 0;" />

        <label for="company_file">Optional: Import Extra Companies (CSV/JSON) into SQLite</label>
        <input type="file" id="company_file" accept=".csv,.json" />
        <div class="actions" style="margin-top: 10px;">
          <button class="btn btn-secondary" onclick="uploadCompanies()">Import into SQLite</button>
        </div>
        <div class="status-box" id="upload-status">Companies &amp; career URLs are managed automatically in <code>data/jobs_hunter.db</code> via ATS probing, Wikidata, and job-board discovery.</div>
      </div>
    </div>

    <div class="card" style="margin-top: 22px; animation: fadeUp 0.56s ease both;">
      <div class="tabs-bar">
        <div class="tabs">
          <button class="tab-btn active" id="tab-jobs-btn" onclick="switchTab('jobs')">Fresh India Job Results</button>
          <button class="tab-btn" id="tab-unmatched-btn" onclick="switchTab('unmatched')">Unmatched Jobs (Stored)</button>
          <button class="tab-btn" id="tab-aa-btn" onclick="switchTab('autoapply')">Auto-Apply Status</button>
          <button class="tab-btn" id="tab-hr-btn" onclick="switchTab('hr')">HR Contacts (Naukri &amp; Hirist DB)</button>
          <button class="tab-btn" id="tab-comp-btn" onclick="switchTab('companies')">SQLite Company Directory</button>
        </div>
        <div id="unmatched-search-wrap" style="display:none; gap:8px; flex-wrap:wrap; align-items:center;">
          <input type="text" id="unmatched-search" placeholder="Search title, company, reason..." style="width:220px;" oninput="loadUnmatchedJobs()" />
          <select id="unmatched-source-filter" style="width:180px;" onchange="loadUnmatchedJobs()">
            <option value="">All Sources</option>
            <option value="hirist">Hirist.tech</option>
            <option value="naukri">Naukri.com</option>
            <option value="career">Career Pages</option>
            <option value="linkedin">LinkedIn</option>
          </select>
          <button class="btn btn-secondary" onclick="loadUnmatchedJobs()">Refresh</button>
        </div>
        <div id="comp-search-wrap" style="display:none; gap:8px; flex-wrap:wrap;">
          <input type="text" id="comp-search" placeholder="Search company, city, ATS..." style="width:240px;" oninput="loadCompaniesPreview()" />
          <button class="btn btn-secondary" onclick="loadCompaniesPreview()">Refresh</button>
        </div>
        <div id="hr-search-wrap" style="display:none; gap:8px; flex-wrap:wrap; align-items:center;">
          <input type="text" id="hr-search" placeholder="Search HR email, phone, company..." style="width:220px;" oninput="loadHrContacts()" />
          <select id="hr-profile-filter" style="width:200px;" onchange="loadHrContacts()">
            <option value="">All Hiring Profiles</option>
          </select>
          <button class="btn btn-secondary" onclick="loadHrContacts()">Refresh</button>
          <a class="btn btn-success" href="/api/hr-contacts/download">Download HR Excel (.xlsx)</a>
        </div>
      </div>

      <div id="panel-jobs">
        <div id="source-summary" style="color: var(--muted); font-size: 0.85rem; margin-bottom: 8px;"></div>
        <div style="overflow-x:auto;">
          <table>
            <thead>
              <tr>
                <th>Title / Designation</th>
                <th>Company</th>
                <th>Location</th>
                <th>Exp</th>
                <th>Matched Skills</th>
                <th>HR Contact</th>
                <th>Score</th>
                <th>Source</th>
                <th>Posted</th>
                <th>Apply</th>
              </tr>
            </thead>
            <tbody id="results-body">
              <tr><td colspan="10" style="color: var(--muted);">Click "Instant Excel from SQLite DB" or "Live Crawl + DB &amp; Create Excel" to preview matched jobs.</td></tr>
            </tbody>
          </table>
        </div>
      </div>

      <div id="panel-unmatched" style="display:none;">
        <div style="color: var(--muted); font-size: 0.85rem; margin-bottom: 8px;">All scanned jobs that did not fit your criteria are stored in SQLite and Excel Sheet 2 categorized as <strong>unmatched</strong> with their filter reason.</div>
        <div style="overflow-x:auto;">
          <table>
            <thead>
              <tr>
                <th>Title / Designation</th>
                <th>Company</th>
                <th>Location</th>
                <th>Exp</th>
                <th>Filter Reason</th>
                <th>Score</th>
                <th>Source</th>
                <th>Posted</th>
                <th>Apply</th>
              </tr>
            </thead>
            <tbody id="unmatched-body">
              <tr><td colspan="9" style="color: var(--muted);">Loading stored unmatched jobs from <code>data/jobs_hunter.db</code>...</td></tr>
            </tbody>
          </table>
        </div>
      </div>

      <div id="panel-aa" style="display:none;">
        <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; margin-bottom:8px;">
          <span style="color: var(--muted); font-size: 0.85rem;">Live tracking of uploaded job URLs: which jobs were applied vs not applied, plus screening Q&amp;A history.</span>
          <a class="btn btn-success" href="/api/auto-apply/download-latest">Download Apply Status Excel (.xlsx)</a>
        </div>
        <div style="overflow-x:auto;">
          <table>
            <thead>
              <tr>
                <th>#</th>
                <th>Job Title</th>
                <th>Company</th>
                <th>Portal</th>
                <th>Status</th>
                <th>Reason / Notes</th>
                <th>Questions &amp; Answers</th>
                <th>URL</th>
              </tr>
            </thead>
            <tbody id="aa-body">
              <tr><td colspan="8" style="color: var(--muted);">Upload an Excel/CSV in the Auto-Apply card above to begin.</td></tr>
            </tbody>
          </table>
        </div>
      </div>

      <div id="panel-hr" style="display:none;">
        <div class="metric-strip" style="margin-top:0; margin-bottom:12px;">
          <div class="metric-chip">Total HR Contacts<strong id="hr-stat-total">0</strong></div>
          <div class="metric-chip">With Email<strong id="hr-stat-email">0</strong></div>
          <div class="metric-chip">With Phone<strong id="hr-stat-phone">0</strong></div>
          <div class="metric-chip">Hiring Profiles<strong id="hr-stat-profiles">0</strong></div>
        </div>
        <div style="overflow-x:auto;">
          <table>
            <thead>
              <tr>
                <th>HR Name</th>
                <th>HR Email</th>
                <th>Phone / Contact</th>
                <th>Company</th>
                <th>Hiring Profile (Flag)</th>
                <th>Job Title</th>
                <th>Location</th>
                <th>Job Link</th>
              </tr>
            </thead>
            <tbody id="hr-body">
              <tr><td colspan="8" style="color: var(--muted);">Loading HR contacts from <code>data/hr_contacts.db</code>...</td></tr>
            </tbody>
          </table>
        </div>
      </div>

      <div id="panel-companies" style="display:none;">
        <div style="overflow-x:auto;">
          <table>
            <thead>
              <tr>
                <th>Company</th>
                <th>Career Page URL</th>
                <th>ATS</th>
                <th>India City</th>
                <th>Discovered Via</th>
                <th>Jobs Found</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody id="companies-body">
              <tr><td colspan="7" style="color: var(--muted);">Loading SQLite company registry...</td></tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>

  <!-- Right-End Detailed Progress & Notification Toast Stack -->
  <div class="toast-stack" id="toast-stack">
    <div class="toast-card" id="search-progress-toast" style="display:none;">
      <div class="toast-head">
        <div class="toast-title-wrap">
          <div class="spinner" id="toast-spinner"></div>
          <div>
            <div style="font-weight:700; font-size:0.94rem;" id="toast-title">Job Hunting in Progress</div>
            <div style="font-size:0.77rem; color:var(--accent);" id="toast-phase">Initializing</div>
          </div>
        </div>
        <div style="display:flex; align-items:center; gap:6px;">
          <span class="badge" id="toast-pct" style="padding:3px 8px; font-size:0.75rem;">0%</span>
          <button class="toast-close" onclick="toggleToastLogs()" title="Minimize/Expand">▾</button>
          <button class="toast-close" onclick="dismissProgressToast()" title="Close">✕</button>
        </div>
      </div>

      <div class="progress-track">
        <div class="progress-fill" id="toast-progress-fill"></div>
      </div>

      <div class="toast-meta">
        <span id="toast-detail" style="color:#e2e8f0; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; max-width:295px;">Starting...</span>
        <span id="toast-elapsed" style="font-variant-numeric:tabular-nums;">0.0s</span>
      </div>

      <div class="toast-sources" id="toast-sources"></div>

      <div class="toast-logs" id="toast-logs"></div>

      <div id="toast-actions" style="display:none; margin-top:10px; justify-content:space-between; align-items:center; gap:8px;">
        <span id="toast-summary-text" style="font-size:0.8rem; color:#86efac;"></span>
        <a class="btn btn-success" href="/api/download-latest" style="padding:7px 12px; font-size:0.82rem;">Download Excel</a>
      </div>
    </div>
  </div>

  <script>
    let _logsExpanded = true;
    let _pollTimer = null;

    function switchTab(tab) {{
      const isJobs = tab === 'jobs';
      const isUnmatched = tab === 'unmatched';
      const isAa = tab === 'autoapply';
      const isHr = tab === 'hr';
      const isComp = tab === 'companies';
      document.getElementById('panel-jobs').style.display = isJobs ? 'block' : 'none';
      document.getElementById('panel-unmatched').style.display = isUnmatched ? 'block' : 'none';
      document.getElementById('panel-aa').style.display = isAa ? 'block' : 'none';
      document.getElementById('panel-hr').style.display = isHr ? 'block' : 'none';
      document.getElementById('panel-companies').style.display = isComp ? 'block' : 'none';
      document.getElementById('unmatched-search-wrap').style.display = isUnmatched ? 'flex' : 'none';
      document.getElementById('comp-search-wrap').style.display = isComp ? 'flex' : 'none';
      document.getElementById('hr-search-wrap').style.display = isHr ? 'flex' : 'none';
      document.getElementById('tab-jobs-btn').classList.toggle('active', isJobs);
      document.getElementById('tab-unmatched-btn').classList.toggle('active', isUnmatched);
      document.getElementById('tab-aa-btn').classList.toggle('active', isAa);
      document.getElementById('tab-hr-btn').classList.toggle('active', isHr);
      document.getElementById('tab-comp-btn').classList.toggle('active', isComp);
      if (isUnmatched) loadUnmatchedJobs();
      if (isAa) refreshAutoApplyStatus();
      if (isComp) loadCompaniesPreview();
      if (isHr) loadHrContacts();
    }}

    function showMiniToast(text, kind = 'info') {{
      const stack = document.getElementById('toast-stack');
      const el = document.createElement('div');
      el.className = 'mini-toast';
      if (kind === 'success') el.style.borderColor = 'rgba(34, 197, 94, 0.55)';
      if (kind === 'warn') el.style.borderColor = 'rgba(245, 158, 11, 0.55)';
      if (kind === 'error') el.style.borderColor = 'rgba(239, 68, 68, 0.55)';
      el.innerHTML = `<span>${{text}}</span><button class="toast-close" onclick="this.parentElement.remove()">✕</button>`;
      stack.prepend(el);
      setTimeout(() => {{ if (el.parentElement) el.remove(); }}, 4500);
    }}

    function toggleToastLogs() {{
      _logsExpanded = !_logsExpanded;
      document.getElementById('toast-logs').style.display = _logsExpanded ? 'flex' : 'none';
    }}

    function dismissProgressToast() {{
      document.getElementById('search-progress-toast').style.display = 'none';
    }}

    function renderSkillPills() {{
      const raw = document.getElementById('resume_skills').value;
      const pills = raw.split(',').map(s => s.trim()).filter(Boolean);
      document.getElementById('skill-pills').innerHTML = pills.map(s => `<span class="pill">${{s}}</span>`).join('');
    }}
    renderSkillPills();
    document.getElementById('resume_skills').addEventListener('input', renderSkillPills);

    async function refreshDaemonStatus() {{
      try {{
        const resp = await fetch('/api/daemon/status');
        const d = await resp.json();
        const pill = document.getElementById('daemon-state-pill');
        const st = d.state || 'stopped';
        pill.innerHTML = `<span class="dot"></span>${{st.toUpperCase()}}`;
        pill.className = 'badge badge-' + st;
        document.getElementById('daemon-activity').innerText = d.activity || 'Idle';
        document.getElementById('m-total-comp').innerText = d.total_companies ?? 0;
        document.getElementById('m-disc-comp').innerText = d.discovered_companies ?? 0;
        document.getElementById('m-crawled-comp').innerText = d.crawled_companies ?? 0;
        document.getElementById('m-total-jobs').innerText = d.total_jobs_indexed ?? 0;
        const mMatched = document.getElementById('m-matched-jobs');
        if (mMatched) mMatched.innerText = d.matched_jobs_count ?? 0;
        const mUnmatched = document.getElementById('m-unmatched-jobs');
        if (mUnmatched) mUnmatched.innerText = d.unmatched_jobs_count ?? 0;
        document.getElementById('company-badge').innerText = `${{d.total_companies ?? 0}} Companies in SQLite`;
        document.getElementById('pause-btn').disabled = (st !== 'running');
        document.getElementById('resume-btn').disabled = (st === 'running');
      }} catch (e) {{}}
    }}
    refreshDaemonStatus();
    setInterval(refreshDaemonStatus, 2500);

    async function pauseDaemon() {{
      await fetch('/api/daemon/pause', {{ method: 'POST' }});
      refreshDaemonStatus();
      showMiniToast('Background crawler paused.', 'warn');
    }}

    async function resumeDaemon() {{
      await fetch('/api/daemon/resume', {{ method: 'POST' }});
      refreshDaemonStatus();
      showMiniToast('Background crawler resumed.', 'success');
    }}

    async function loadCompaniesPreview() {{
      const q = encodeURIComponent(document.getElementById('comp-search').value || '');
      const resp = await fetch(`/api/companies?limit=40&search=${{q}}`);
      const data = await resp.json();
      const tbody = document.getElementById('companies-body');
      const items = data.companies || [];
      if (!items.length) {{
        tbody.innerHTML = '<tr><td colspan="7" style="color:var(--muted);">No matching companies in SQLite yet.</td></tr>';
        return;
      }}
      tbody.innerHTML = items.map(c => `
        <tr>
          <td><strong>${{c.name}}</strong></td>
          <td><a class="apply-link" href="${{c.career_url}}" target="_blank" rel="noopener">${{c.career_url}}</a></td>
          <td>${{c.ats_type}}</td>
          <td>${{c.hq_india_city || '-'}}</td>
          <td>${{c.source_discovered}}</td>
          <td>${{c.jobs_found_count}}</td>
          <td>${{c.status}}</td>
        </tr>
      `).join('');
    }}

    async function loadHrContacts() {{
      const q = encodeURIComponent(document.getElementById('hr-search').value || '');
      const profEl = document.getElementById('hr-profile-filter');
      const selectedProfile = profEl ? profEl.value : '';
      const profParam = encodeURIComponent(selectedProfile);
      const resp = await fetch(`/api/hr-contacts?limit=250&search=${{q}}&profile=${{profParam}}`);
      const data = await resp.json();
      const stats = data.stats || {{}};
      document.getElementById('hr-stat-total').innerText = stats.total_hr_contacts ?? 0;
      document.getElementById('hr-stat-email').innerText = stats.with_email ?? 0;
      document.getElementById('hr-stat-phone').innerText = stats.with_phone ?? 0;
      document.getElementById('hr-stat-profiles').innerText = stats.distinct_profiles ?? 0;

      if (profEl) {{
        const profiles = data.profiles || [];
        const options = ['<option value="">All Hiring Profiles</option>'].concat(
          profiles.map(p => `<option value="${{p}}" ${{p === selectedProfile ? 'selected' : ''}}>${{p}}</option>`)
        );
        profEl.innerHTML = options.join('');
      }}

      const tbody = document.getElementById('hr-body');
      const items = data.contacts || [];
      if (!items.length) {{
        tbody.innerHTML = '<tr><td colspan="8" style="color:var(--muted);">No HR emails or phone numbers captured yet. Run Naukri search to collect HR details from job descriptions.</td></tr>';
        return;
      }}
      tbody.innerHTML = items.map(h => `
        <tr>
          <td>${{h.hr_name || '-'}}</td>
          <td>${{h.email ? `<a class="apply-link" href="mailto:${{h.email}}">${{h.email}}</a>` : '-'}}</td>
          <td>${{h.phone ? `<a class="apply-link" href="tel:${{h.phone.replace(/\\s+/g, '')}}">${{h.phone}}</a>` : '-'}}</td>
          <td><strong>${{h.company_name}}</strong></td>
          <td><span class="pill">${{h.hiring_profile}}</span></td>
          <td>${{h.job_title || '-'}}</td>
          <td>${{h.location || 'India'}}</td>
          <td>${{h.apply_link ? `<a class="apply-link" href="${{h.apply_link}}" target="_blank" rel="noopener">View Job &#8599;</a>` : '-'}}</td>
        </tr>
      `).join('');
    }}

    async function uploadResume() {{
      const fileInput = document.getElementById('resume_file');
      if (!fileInput.files.length) {{ showMiniToast('Select a PDF, DOCX, or TXT resume first.', 'warn'); return; }}
      const fd = new FormData();
      fd.append('file', fileInput.files[0]);
      document.getElementById('upload-status').innerText = 'Extracting skills from resume...';
      const resp = await fetch('/api/upload-resume', {{ method: 'POST', body: fd }});
      const data = await resp.json();
      if (!resp.ok) {{
        document.getElementById('upload-status').innerText = 'Error: ' + (data.detail || 'Upload failed');
        showMiniToast('Resume upload failed', 'error');
        return;
      }}
      document.getElementById('resume_skills').value = (data.skills || []).join(', ');
      document.getElementById('resume-path').innerText = data.resume_path || '';
      if (data.experience_hint !== null && data.experience_hint !== undefined) {{
        document.getElementById('experience').value = data.experience_hint;
      }}
      renderSkillPills();
      document.getElementById('upload-status').innerText = `Extracted ${{data.skills.length}} key skills from resume!`;
      showMiniToast(`Extracted ${{data.skills.length}} key skills from resume.`, 'success');
    }}

    async function uploadCompanies() {{
      const fileInput = document.getElementById('company_file');
      if (!fileInput.files.length) {{ showMiniToast('Select a CSV or JSON file first.', 'warn'); return; }}
      const fd = new FormData();
      fd.append('file', fileInput.files[0]);
      const resp = await fetch('/api/import-companies', {{ method: 'POST', body: fd }});
      const data = await resp.json();
      if (!resp.ok) {{
        document.getElementById('upload-status').innerText = 'Error: ' + (data.detail || 'Import failed');
        showMiniToast('Company import failed', 'error');
        return;
      }}
      document.getElementById('upload-status').innerText = `Added ${{data.added}} new companies to SQLite (Total: ${{data.total}}).`;
      showMiniToast(`Imported ${{data.added}} companies (Total: ${{data.total}}).`, 'success');
      refreshDaemonStatus();
      loadCompaniesPreview();
    }}

    function collectPayload() {{
      return {{
        keywords: document.getElementById('keywords').value,
        location: document.getElementById('location').value,
        experience_years: parseFloat(document.getElementById('experience').value || '0'),
        resume_skills: document.getElementById('resume_skills').value,
        resume_path: document.getElementById('resume-path').innerText === 'None' ? '' : document.getElementById('resume-path').innerText,
        max_companies: parseInt(document.getElementById('max_companies').value || '5000'),
        include_naukri: document.getElementById('inc_naukri').checked,
        include_linkedin: document.getElementById('inc_linkedin').checked,
        include_career_pages: document.getElementById('inc_careers').checked,
        include_aggregators: document.getElementById('inc_aggs').checked,
        send_email: document.getElementById('send_email').checked,
        email_to: document.getElementById('email_to').value
      }};
    }}

    async function saveProfileOnly() {{
      const resp = await fetch('/api/profile', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify(collectPayload())
      }});
      const data = await resp.json();
      document.getElementById('status-box').innerText = data.message || 'Profile saved.';
      showMiniToast('Morning profile saved to config/profile.json.', 'success');
    }}

    function renderUnmatchedRows(items) {{
      const tbody = document.getElementById('unmatched-body');
      if (!tbody) return;
      if (!items || !items.length) {{
        tbody.innerHTML = '<tr><td colspan="9" style="color:var(--muted);">No unmatched jobs stored for this filter yet.</td></tr>';
        return;
      }}
      tbody.innerHTML = items.map(j => `
        <tr>
          <td><strong>${{j.title}}</strong><br><small style="color:var(--muted);">${{(j.description || '').slice(0, 100)}}...</small></td>
          <td>${{j.company}}</td>
          <td>${{j.location || 'India'}}</td>
          <td>${{j.experience || j.experience_text || '-'}}</td>
          <td><span class="pill" style="background:rgba(245,158,11,0.16); color:#fde68a;">${{j.filter_reason || 'Unmatched'}}</span></td>
          <td><strong>${{j.relevance_score ?? 0}}%</strong></td>
          <td>${{j.source}}</td>
          <td>${{j.posted_raw || 'Recently'}}</td>
          <td><a class="apply-link" href="${{j.apply_link}}" target="_blank" rel="noopener">Apply &#8599;</a></td>
        </tr>
      `).join('');
    }}

    async function loadUnmatchedJobs() {{
      const q = encodeURIComponent((document.getElementById('unmatched-search') || {{value:''}}).value || '');
      const src = encodeURIComponent((document.getElementById('unmatched-source-filter') || {{value:''}}).value || '');
      const resp = await fetch(`/api/jobs?match_status=unmatched&limit=300&search=${{q}}&source=${{src}}`);
      const data = await resp.json();
      renderUnmatchedRows(data.jobs || []);
    }}

    function renderResult(r) {{
      document.getElementById('download-btn').style.display = 'inline-flex';
      document.getElementById('status-box').innerText =
        `Done! Matched ${{r.matched_count}} fresh India jobs + ${{r.unmatched_count ?? 0}} unmatched stored in SQLite & Sheet 2. Excel saved: ${{r.excel_path}}` +
        (r.email_sent ? ` | Email: ${{r.email_message}}` : '');
      document.getElementById('source-summary').innerText =
        (r.statuses || []).map(s => `${{s.source}}: ${{s.fetched_count}} (${{s.status}})`).join('  •  ');
      const tbody = document.getElementById('results-body');
      if (!r.top_jobs || !r.top_jobs.length) {{
        tbody.innerHTML = '<tr><td colspan="10">No matching India jobs found for these filters yet.</td></tr>';
      }} else {{
        tbody.innerHTML = r.top_jobs.map(j => `
          <tr>
            <td><strong>${{j.title}}</strong><br><small style="color:var(--muted);">${{(j.description || '').slice(0, 110)}}...</small></td>
            <td>${{j.company}}</td>
            <td>${{j.location}}</td>
            <td>${{j.experience || '-'}}</td>
            <td>${{(j.matched_skills || []).join(', ') || '-'}}</td>
            <td>${{j.hr_contact || '-'}}</td>
            <td><strong>${{j.relevance_score}}%</strong></td>
            <td>${{j.source}}</td>
            <td>${{j.posted_raw || 'Recently'}}</td>
            <td><a class="apply-link" href="${{j.apply_link}}" target="_blank" rel="noopener">Apply &#8599;</a></td>
          </tr>
        `).join('');
      }}
      if (r.unmatched_jobs) {{
        renderUnmatchedRows(r.unmatched_jobs);
      }}
      refreshDaemonStatus();
    }}

    async function exportFromSqlite() {{
      document.getElementById('status-box').innerText = 'Filtering SQLite background job index & generating Excel...';
      const resp = await fetch('/api/export-from-db', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify(collectPayload())
      }});
      const data = await resp.json();
      if (!resp.ok) {{
        document.getElementById('status-box').innerText = 'Error: ' + (data.detail || 'Export failed');
        showMiniToast('SQLite export failed', 'error');
        return;
      }}
      renderResult(data);
      showMiniToast(`Excel created with ${{data.matched_count}} matched India jobs!`, 'success');
    }}

    function updateProgressToast(data) {{
      const toast = document.getElementById('search-progress-toast');
      toast.style.display = 'block';
      toast.classList.remove('toast-done', 'toast-error');

      const pct = Math.min(100, Math.max(0, data.percent || 0));
      const fill = document.getElementById('toast-progress-fill');
      fill.style.width = `${{pct}}%`;
      fill.classList.remove('done');

      document.getElementById('toast-pct').innerText = `${{pct}}%`;
      document.getElementById('toast-phase').innerText = data.phase || 'Running';
      document.getElementById('toast-detail').innerText = data.status || 'Working...';
      document.getElementById('toast-elapsed').innerText = `${{(data.elapsed_seconds || 0).toFixed(1)}}s`;

      const counts = data.source_counts || {{}};
      const chips = Object.entries(counts).map(([k, v]) => `<span class="src-chip">${{k}}: <strong>${{v}}</strong></span>`);
      if (data.companies_total > 0) {{
        chips.unshift(`<span class="src-chip">Companies: <strong>${{data.companies_done}}/${{data.companies_total}}</strong></span>`);
      }}
      document.getElementById('toast-sources').innerHTML = chips.join('');

      const logsEl = document.getElementById('toast-logs');
      const logs = data.logs || [];
      logsEl.innerHTML = logs.map(item => `
        <div class="log-row">
          <span class="log-time">[${{item.time}}]</span>
          <span>${{item.icon || '•'}} ${{item.message}}</span>
        </div>
      `).join('');
      logsEl.scrollTop = logsEl.scrollHeight;

      const spinner = document.getElementById('toast-spinner');
      const actions = document.getElementById('toast-actions');
      if (data.running) {{
        document.getElementById('toast-title').innerText = 'Live Job Hunting in Progress';
        spinner.style.display = 'block';
        actions.style.display = 'none';
      }} else if (data.error) {{
        toast.classList.add('toast-error');
        document.getElementById('toast-title').innerText = 'Job Search Failed';
        spinner.style.display = 'none';
        actions.style.display = 'none';
      }} else if (data.last_result) {{
        toast.classList.add('toast-done');
        fill.style.width = '100%';
        fill.classList.add('done');
        document.getElementById('toast-pct').innerText = '100%';
        document.getElementById('toast-title').innerText = 'Job Hunt Complete';
        spinner.style.display = 'none';
        actions.style.display = 'flex';
        document.getElementById('toast-summary-text').innerText = `${{data.last_result.matched_count}} fresh India jobs exported`;
      }}
    }}

    async function startSearch() {{
      const btn = document.getElementById('run-btn');
      btn.disabled = true;
      document.getElementById('status-box').innerText = 'Live crawl started — watch detailed progress in the top-right toast.';
      updateProgressToast({{
        running: true,
        phase: 'Starting',
        percent: 2,
        status: 'Dispatching India crawlers...',
        elapsed_seconds: 0,
        source_counts: {{}},
        logs: [{{ time: new Date().toLocaleTimeString(), icon: '⟳', message: 'Starting live crawl across India job sources...' }}]
      }});

      const resp = await fetch('/api/search', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify(collectPayload())
      }});
      if (!resp.ok) {{
        const err = await resp.json();
        document.getElementById('status-box').innerText = 'Error: ' + (err.detail || 'Search failed');
        showMiniToast(err.detail || 'Search failed', 'error');
        btn.disabled = false;
        return;
      }}
      if (_pollTimer) clearTimeout(_pollTimer);
      pollStatus();
    }}

    async function pollStatus() {{
      try {{
        const resp = await fetch('/api/status');
        const data = await resp.json();
        document.getElementById('status-box').innerText = data.status;
        updateProgressToast(data);
        if (data.running) {{
          _pollTimer = setTimeout(pollStatus, 450);
          return;
        }}
        document.getElementById('run-btn').disabled = false;
        if (data.last_result) {{
          renderResult(data.last_result);
          refreshDaemonStatus();
        }}
      }} catch (e) {{
        _pollTimer = setTimeout(pollStatus, 1000);
      }}
    }}

    // Re-attach progress toast if user refreshes page mid-crawl
    (async function checkActiveSearchOnLoad() {{
      try {{
        const resp = await fetch('/api/status');
        const data = await resp.json();
        if (data.running) {{
          document.getElementById('run-btn').disabled = true;
          updateProgressToast(data);
          pollStatus();
        }}
      }} catch (e) {{}}
    }})();

    const PORTAL_LABELS = {{ naukri: 'Naukri.com', hirist: 'Hirist.tech' }};

    function applyPortalSnapshot(portal, d) {{
      const modePill = document.getElementById(`${{portal}}-mode-pill`);
      if (modePill) {{
        modePill.innerText = d.headless_mode ? 'HEADLESS' : 'DESKTOP';
      }}
      const deskBtn = document.getElementById(`${{portal}}-desktop-btn`);
      if (deskBtn) {{
        deskBtn.style.display = d.desktop_display_available === false ? 'none' : 'inline-flex';
      }}
      const otpRow = document.getElementById(`${{portal}}-otp-row`);
      if (otpRow) {{
        otpRow.style.display = d.otp_required ? 'flex' : 'none';
      }}

      const authPill = document.getElementById(`${{portal}}-auth-pill`);
      if (d.account_accessible) {{
        authPill.innerText = d.account_name ? `ACCESSIBLE (${{d.account_name}})` : 'ACCESSIBLE';
        authPill.className = 'badge badge-running';
      }} else {{
        authPill.innerText = 'LOGIN REQUIRED';
        authPill.className = 'badge badge-paused';
      }}
      const runPill = document.getElementById(`${{portal}}-run-pill`);
      const st = d.search_state || 'idle';
      runPill.innerHTML = st === 'running' ? '<span class="dot"></span>RUNNING' : st.toUpperCase();
      runPill.className = 'badge ' + (st === 'running' ? 'badge-running' : (st === 'completed' ? 'badge' : 'badge-stopped'));

      document.getElementById(`${{portal}}-activity`).innerText = d.activity || '';
      document.getElementById(`${{portal}}-pages`).innerText = d.pages_scanned ?? 0;
      document.getElementById(`${{portal}}-raw`).innerText = d.raw_count ?? 0;
      document.getElementById(`${{portal}}-matched`).innerText = d.matched_count ?? 0;
      document.getElementById(`${{portal}}-unmatched`).innerText = d.unmatched_count ?? 0;
      const hrChip = document.getElementById(`${{portal}}-hr`);
      if (hrChip) hrChip.innerText = d.hr_contacts_count ?? 0;

      document.getElementById(`${{portal}}-start-btn`).disabled = (st === 'running');
      document.getElementById(`${{portal}}-stop-btn`).disabled = (st !== 'running');
      document.getElementById(`${{portal}}-dl-btn`).style.display = d.last_excel_path ? 'inline-flex' : 'none';
    }}

    async function refreshPortalStatus(portal) {{
      try {{
        const resp = await fetch(`/api/${{portal}}/status`);
        applyPortalSnapshot(portal, await resp.json());
      }} catch (e) {{}}
    }}
    ['naukri', 'hirist'].forEach(p => refreshPortalStatus(p));
    setInterval(() => {{ ['naukri', 'hirist'].forEach(p => refreshPortalStatus(p)); }}, 2000);

    async function portalSendOtp(portal) {{
      const label = PORTAL_LABELS[portal] || portal;
      const mobile = document.getElementById(`${{portal}}-mobile`).value.trim();
      if (!mobile) {{ showMiniToast(`Enter your 10-digit ${{label}} mobile number.`, 'warn'); return; }}
      const btn = document.getElementById(`${{portal}}-hl-btn`);
      btn.disabled = true;
      showMiniToast(`Requesting ${{label}} OTP headlessly...`, 'info');
      try {{
        const resp = await fetch(`/api/${{portal}}/send-otp`, {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify({{ mobile }})
        }});
        const data = await resp.json();
        applyPortalSnapshot(portal, data);
        if (data.account_accessible) {{
          showMiniToast(`${{label}} session is already active!`, 'success');
        }} else if (data.otp_required) {{
          showMiniToast(`OTP sent to your mobile for ${{label}} — enter it below and click Verify OTP.`, 'success');
          const otpInput = document.getElementById(`${{portal}}-otp`);
          if (otpInput) otpInput.focus();
        }} else {{
          showMiniToast(data.last_error || `Could not send ${{label}} OTP.`, 'error');
        }}
      }} finally {{
        btn.disabled = false;
      }}
    }}

    async function portalSubmitOtp(portal) {{
      const label = PORTAL_LABELS[portal] || portal;
      const otp = document.getElementById(`${{portal}}-otp`).value.trim();
      if (!otp) {{ showMiniToast('Enter the OTP code.', 'warn'); return; }}
      const btn = document.getElementById(`${{portal}}-otp-btn`);
      if (btn) btn.disabled = true;
      try {{
        const resp = await fetch(`/api/${{portal}}/submit-otp`, {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify({{ otp }})
        }});
        const data = await resp.json();
        applyPortalSnapshot(portal, data);
        if (data.account_accessible) {{
          document.getElementById(`${{portal}}-otp`).value = '';
          showMiniToast(`Mobile OTP verified! Ready to start ${{label}} search.`, 'success');
        }} else {{
          showMiniToast(data.last_error || 'OTP failed', 'error');
        }}
      }} finally {{
        if (btn) btn.disabled = false;
      }}
    }}

    async function portalImportCookies(portal) {{
      const label = PORTAL_LABELS[portal] || portal;
      const cookies = document.getElementById(`${{portal}}-cookies`).value.trim();
      if (!cookies) {{ showMiniToast(`Paste ${{label}} cookies first.`, 'warn'); return; }}
      showMiniToast(`Importing ${{label}} cookies & verifying access...`, 'info');
      const resp = await fetch(`/api/${{portal}}/import-cookies`, {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ cookies }})
      }});
      const data = await resp.json();
      applyPortalSnapshot(portal, data);
      showMiniToast(data.account_accessible ? `${{label}} cookies verified!` : (data.last_error || 'Cookies not signed in'), data.account_accessible ? 'success' : 'error');
    }}

    async function portalOpenLogin(portal) {{
      const label = PORTAL_LABELS[portal] || portal;
      showMiniToast(`Opening ${{label}} login browser window...`, 'info');
      const resp = await fetch(`/api/${{portal}}/open-login`, {{ method: 'POST' }});
      const data = await resp.json();
      if (!resp.ok) {{ showMiniToast(data.detail || `Could not open ${{label}} window`, 'error'); return; }}
      applyPortalSnapshot(portal, data);
    }}

    async function portalTestAccess(portal) {{
      const label = PORTAL_LABELS[portal] || portal;
      showMiniToast(`Testing ${{label}} account accessibility...`, 'info');
      const resp = await fetch(`/api/${{portal}}/test-access`, {{ method: 'POST' }});
      const data = await resp.json();
      applyPortalSnapshot(portal, data);
      showMiniToast(data.account_accessible ? `${{label}} account verified accessible!` : `Not logged in yet on ${{label}}.`, data.account_accessible ? 'success' : 'warn');
    }}

    async function portalStartSearch(portal) {{
      const label = PORTAL_LABELS[portal] || portal;
      const resp = await fetch(`/api/${{portal}}/start`, {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify(collectPayload())
      }});
      const data = await resp.json();
      if (!resp.ok) {{ showMiniToast(data.detail || `Could not start ${{label}} search`, 'error'); return; }}
      applyPortalSnapshot(portal, data);
      showMiniToast(`${{label}} background search started! Click Stop anytime to export Excel.`, 'success');
    }}

    async function portalStopSearch(portal) {{
      const label = PORTAL_LABELS[portal] || portal;
      showMiniToast(`Stopping ${{label}} search & creating separate ${{label}} Excel...`, 'warn');
      const resp = await fetch(`/api/${{portal}}/stop`, {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify(collectPayload())
      }});
      const data = await resp.json();
      applyPortalSnapshot(portal, data);
      refreshDaemonStatus();
      loadUnmatchedJobs();
      showMiniToast(`${{label}} Excel saved (${{data.matched_count}} matched, ${{data.unmatched_count}} unmatched stored).`, 'success');
    }}

    let _renderedQaKey = '';
    let _activeQaItems = [];

    function _escHtml(val) {{
      return String(val ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
    }}

    function applyAutoApplySnapshot(d) {{
      const st = d.state || 'idle';
      const pill = document.getElementById('aa-state-pill');
      if (pill) {{
        pill.innerHTML = (st === 'running' || st === 'waiting_for_answer') ? `<span class="dot"></span>${{st.replace(/_/g, ' ').toUpperCase()}}` : st.toUpperCase();
        pill.className = 'badge ' + (st === 'running' ? 'badge-running' : (st === 'waiting_for_answer' ? 'badge-paused' : (st === 'completed' ? 'badge' : 'badge-stopped')));
      }}
      document.getElementById('aa-activity').innerText = d.activity || '';
      document.getElementById('aa-total').innerText = d.total_count ?? 0;
      document.getElementById('aa-applied').innerText = d.applied_count ?? 0;
      document.getElementById('aa-already').innerText = d.already_applied_count ?? 0;
      document.getElementById('aa-not-applied').innerText = (d.not_applied_count ?? 0) + (d.skipped_count ?? 0);
      document.getElementById('aa-pending').innerText = d.pending_count ?? 0;

      const busy = (st === 'running' || st === 'waiting_for_answer' || st === 'stopping');
      document.getElementById('aa-start-btn').disabled = busy;
      document.getElementById('aa-stop-btn').disabled = !busy;
      document.getElementById('aa-dl-btn').style.display = d.last_excel_path ? 'inline-flex' : 'none';

      const qaBox = document.getElementById('aa-qa-box');
      if (st === 'waiting_for_answer' && d.pending_question) {{
        qaBox.style.display = 'block';
        const pq = d.pending_question;
        const qaKey = JSON.stringify(pq);
        if (qaKey !== _renderedQaKey) {{
          _renderedQaKey = qaKey;
          _activeQaItems = pq.questions || [];
          document.getElementById('aa-qa-job-meta').innerText = `${{pq.portal}} • ${{pq.company}} — ${{pq.title}}`;
          const fieldsEl = document.getElementById('aa-qa-fields');
          fieldsEl.innerHTML = _activeQaItems.map((q, idx) => {{
            const qid = _escHtml(q.id || `q_${{idx}}`);
            const prompt = _escHtml(q.prompt || `Question ${{idx + 1}}`);
            const opts = q.options || [];
            if ((q.field_type === 'radio' || q.field_type === 'checkbox') && opts.length) {{
              const inputType = q.field_type === 'checkbox' ? 'checkbox' : 'radio';
              return `
                <div style="margin-top:8px;">
                  <label style="color:#e2e8f0; margin-top:4px;">${{prompt}}</label>
                  <div style="display:flex; gap:10px; flex-wrap:wrap; margin-top:4px;">
                    ${{opts.map(opt => `<label style="display:inline-flex; align-items:center; gap:5px; margin:0; color:#cbd5e1; cursor:pointer;"><input type="${{inputType}}" name="aa-q-${{qid}}" value="${{_escHtml(opt)}}" style="width:auto;" /> ${{_escHtml(opt)}}</label>`).join('')}}
                  </div>
                  <input type="text" id="aa-q-custom-${{qid}}" placeholder="Or type custom answer..." style="margin-top:6px;" />
                </div>`;
            }}
            if (q.field_type === 'select' && opts.length) {{
              return `
                <div style="margin-top:8px;">
                  <label style="color:#e2e8f0; margin-top:4px;">${{prompt}}</label>
                  <select id="aa-q-sel-${{qid}}">
                    <option value="">-- Select --</option>
                    ${{opts.map(opt => `<option value="${{_escHtml(opt)}}">${{_escHtml(opt)}}</option>`).join('')}}
                  </select>
                </div>`;
            }}
            return `
              <div style="margin-top:8px;">
                <label style="color:#e2e8f0; margin-top:4px;">${{prompt}}</label>
                <input type="text" id="aa-q-txt-${{qid}}" placeholder="Type your answer..." />
              </div>`;
          }}).join('');
        }}
      }} else {{
        qaBox.style.display = 'none';
        _renderedQaKey = '';
        _activeQaItems = [];
      }}

      const tbody = document.getElementById('aa-body');
      const items = d.jobs || [];
      if (tbody && items.length) {{
        tbody.innerHTML = items.map(j => {{
          const badgeCls = (j.status === 'Applied' || j.status === 'Already Applied')
            ? 'badge-running'
            : (j.status === 'Not Applied' || j.status === 'Skipped' ? 'badge-stopped' : 'badge-paused');
          const qaTxt = (j.qa_history || []).join(' | ') || '-';
          return `
            <tr>
              <td>${{j.index}}</td>
              <td><strong>${{_escHtml(j.title || '-')}}</strong></td>
              <td>${{_escHtml(j.company || '-')}}</td>
              <td>${{_escHtml(j.portal)}}</td>
              <td><span class="badge ${{badgeCls}}">${{_escHtml(j.status)}}</span></td>
              <td>${{_escHtml(j.reason || '-')}}</td>
              <td><small style="color:var(--muted);">${{_escHtml(qaTxt)}}</small></td>
              <td><a class="apply-link" href="${{_escHtml(j.url)}}" target="_blank" rel="noopener">Open &#8599;</a></td>
            </tr>`;
        }}).join('');
      }}
    }}

    async function refreshAutoApplyStatus() {{
      try {{
        const resp = await fetch('/api/auto-apply/status');
        applyAutoApplySnapshot(await resp.json());
      }} catch (e) {{}}
    }}
    refreshAutoApplyStatus();
    setInterval(refreshAutoApplyStatus, 1800);

    async function aaUploadAndStart() {{
      const fileInput = document.getElementById('aa-file');
      if (!fileInput.files.length) {{ showMiniToast('Select an Excel (.xlsx) or CSV file with job URLs first.', 'warn'); return; }}
      const fd = new FormData();
      fd.append('file', fileInput.files[0]);
      showMiniToast('Uploading Excel & starting auto-apply...', 'info');
      const resp = await fetch('/api/auto-apply/upload-and-start', {{ method: 'POST', body: fd }});
      const data = await resp.json();
      if (!resp.ok) {{ showMiniToast(data.detail || 'Could not start auto-apply', 'error'); return; }}
      applyAutoApplySnapshot(data);
      switchTab('autoapply');
      showMiniToast(`Auto-apply started for ${{data.total_count}} job URL(s)!`, 'success');
    }}

    async function aaSubmitAnswer() {{
      const answers = {{}};
      _activeQaItems.forEach((q, idx) => {{
        const qid = q.id || `q_${{idx}}`;
        if (q.field_type === 'radio') {{
          const checked = document.querySelector(`input[name="aa-q-${{qid}}"]:checked`);
          const custom = document.getElementById(`aa-q-custom-${{qid}}`);
          answers[qid] = (checked ? checked.value : '') || (custom ? custom.value.trim() : '');
        }} else if (q.field_type === 'checkbox') {{
          const checked = Array.from(document.querySelectorAll(`input[name="aa-q-${{qid}}"]:checked`)).map(el => el.value);
          const custom = document.getElementById(`aa-q-custom-${{qid}}`);
          answers[qid] = checked.length ? checked : (custom ? custom.value.trim() : '');
        }} else if (q.field_type === 'select') {{
          const sel = document.getElementById(`aa-q-sel-${{qid}}`);
          answers[qid] = sel ? sel.value : '';
        }} else {{
          const txt = document.getElementById(`aa-q-txt-${{qid}}`);
          answers[qid] = txt ? txt.value.trim() : '';
        }}
      }});
      const resp = await fetch('/api/auto-apply/answer', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ answers }})
      }});
      applyAutoApplySnapshot(await resp.json());
      showMiniToast('Answer submitted to job portal!', 'success');
    }}

    async function aaSkipJob() {{
      const resp = await fetch('/api/auto-apply/skip', {{ method: 'POST' }});
      applyAutoApplySnapshot(await resp.json());
      showMiniToast('Skipped current job.', 'warn');
    }}

    async function aaStop() {{
      const resp = await fetch('/api/auto-apply/stop', {{ method: 'POST' }});
      applyAutoApplySnapshot(await resp.json());
      showMiniToast('Auto-apply stopped & status Excel saved.', 'warn');
    }}
  </script>
</body>
</html>"""


@app.get("/api/daemon/status")
async def api_daemon_status() -> JSONResponse:
    return JSONResponse(daemon.status_snapshot())


@app.post("/api/daemon/start")
async def api_daemon_start() -> JSONResponse:
    daemon.start()
    return JSONResponse(daemon.status_snapshot())


@app.post("/api/daemon/pause")
async def api_daemon_pause() -> JSONResponse:
    daemon.pause()
    return JSONResponse(daemon.status_snapshot())


@app.post("/api/daemon/resume")
async def api_daemon_resume() -> JSONResponse:
    daemon.resume()
    return JSONResponse(daemon.status_snapshot())


@app.get("/api/companies")
async def api_list_companies(limit: int = 50, search: str = "") -> JSONResponse:
    rows = db.list_companies_preview(limit=min(limit, 500), search=search)
    return JSONResponse({"companies": rows, "stats": db.get_stats()})


@app.post("/api/upload-resume")
async def api_upload_resume(file: UploadFile = File(...)) -> JSONResponse:
    suffix = Path(file.filename or "resume.pdf").suffix.lower()
    if suffix not in {".pdf", ".docx", ".txt", ".md"}:
        raise HTTPException(status_code=400, detail="Unsupported format. Please upload PDF, DOCX, or TXT.")
    dest = RESUME_DIR / (Path(file.filename or f"resume{suffix}").name)
    with dest.open("wb") as out:
        shutil.copyfileobj(file.file, out)

    parsed = parse_resume(dest)
    profile = load_profile()
    profile["resume_path"] = str(dest)
    profile["resume_skills"] = parsed["skills"]
    if parsed.get("experience_hint") is not None:
        profile["experience_years"] = parsed["experience_hint"]
    save_profile(profile)

    return JSONResponse({
        "resume_path": str(dest),
        "skills": parsed["skills"],
        "experience_hint": parsed["experience_hint"],
    })


@app.post("/api/import-companies")
async def api_import_companies(file: UploadFile = File(...)) -> JSONResponse:
    suffix = Path(file.filename or "companies.csv").suffix.lower()
    if suffix not in {".csv", ".json"}:
        raise HTTPException(status_code=400, detail="Upload a .csv or .json file with 'name' and 'career_url'.")
    tmp_path = BASE_DIR / "data" / "cache" / f"upload_{Path(file.filename or 'list.csv').name}"
    tmp_path.parent.mkdir(parents=True, exist_ok=True)
    with tmp_path.open("wb") as out:
        shutil.copyfileobj(file.file, out)

    rows = parse_uploaded_company_file(tmp_path)
    entries = [
        CompanyEntry(
            name=(r.get("name") or r.get("company") or "").strip(),
            career_url=(r.get("career_url") or r.get("url") or "").strip(),
            ats_type=(r.get("ats_type") or "auto").strip().lower(),
            ats_token=(r.get("ats_token") or "").strip(),
            hq_india_city=(r.get("hq_india_city") or r.get("city") or "").strip(),
            industry=(r.get("industry") or "").strip(),
        )
        for r in rows
        if (r.get("name") or r.get("company")) and (r.get("career_url") or r.get("url"))
    ]
    added_db = db.upsert_companies(entries, source_discovered="manual_upload")
    _, total_csv = merge_companies_into_registry(rows)
    total_db = db.get_stats()["total_companies"]
    return JSONResponse({"added": added_db, "total": max(total_db, total_csv)})


def _request_to_profile(req: SearchRequest) -> dict:
    keywords = [k.strip() for k in req.keywords.split(",") if k.strip()]
    skills = [s.strip() for s in req.resume_skills.split(",") if s.strip()]
    return {
        "keywords": keywords,
        "location": req.location.strip() or "India",
        "experience_years": req.experience_years,
        "resume_path": req.resume_path.strip(),
        "resume_skills": skills,
        "max_companies": min(max(req.max_companies, 1), 5000),
        "min_score": req.min_score,
        "include_naukri": req.include_naukri,
        "include_linkedin": req.include_linkedin,
        "include_career_pages": req.include_career_pages,
        "include_aggregators": req.include_aggregators,
        "email_enabled": req.send_email,
        "email_to": req.email_to.strip(),
    }


def _profile_to_criteria(profile: dict) -> SearchCriteria:
    return SearchCriteria(
        keywords=profile["keywords"],
        location=profile["location"],
        experience_years=profile["experience_years"],
        resume_skills=profile["resume_skills"],
        resume_path=profile["resume_path"] or None,
        max_companies=profile["max_companies"],
        min_score=profile["min_score"],
        include_naukri=profile["include_naukri"],
        include_linkedin=profile["include_linkedin"],
        include_career_pages=profile["include_career_pages"],
        include_aggregators=profile["include_aggregators"],
    )


@app.post("/api/profile")
async def api_save_profile(req: SearchRequest) -> JSONResponse:
    profile = _request_to_profile(req)
    save_profile(profile)
    return JSONResponse({"message": "Morning profile & preferences saved to config/profile.json."})


@app.post("/api/export-from-db")
async def api_export_from_db(req: SearchRequest) -> JSONResponse:
    profile = _request_to_profile(req)
    save_profile(profile)
    criteria = _profile_to_criteria(profile)
    res = export_from_sqlite(
        criteria=criteria,
        db=db,
        send_email=req.send_email,
        email_to=req.email_to or None,
    )
    _RUN_STATE["last_result"] = res
    return JSONResponse(res)


def _append_log(message: str, icon: str = "⟳") -> None:
    now_str = datetime.now(IST).strftime("%H:%M:%S")
    logs = _RUN_STATE["logs"]
    # Collapse consecutive career-page batch updates cleanly so log stays readable
    if logs and "Crawled " in message and "Crawled " in logs[-1]["message"]:
        logs[-1] = {"time": now_str, "icon": icon, "message": message}
    else:
        logs.append({"time": now_str, "icon": icon, "message": message})
        if len(logs) > 25:
            del logs[:-25]


async def _background_search(req: SearchRequest) -> None:
    _RUN_STATE.update(
        {
            "running": True,
            "status": "Initializing India job search...",
            "phase": "Initializing",
            "percent": 2,
            "started_at": time.monotonic(),
            "elapsed_seconds": 0.0,
            "companies_done": 0,
            "companies_total": 0,
            "jobs_found": 0,
            "source_counts": {},
            "logs": [],
            "error": "",
        }
    )
    _append_log("Starting live India job search...", "⟳")
    try:
        profile = _request_to_profile(req)
        save_profile(profile)
        criteria = _profile_to_criteria(profile)

        def _on_event(evt: dict) -> None:
            msg = evt.get("message", "")
            phase = evt.get("phase", _RUN_STATE["phase"])
            _RUN_STATE["status"] = msg
            _RUN_STATE["phase"] = phase
            _RUN_STATE["elapsed_seconds"] = round(time.monotonic() - _RUN_STATE["started_at"], 1)
            if "percent" in evt:
                _RUN_STATE["percent"] = evt["percent"]
            if "source_counts" in evt:
                _RUN_STATE["source_counts"] = evt["source_counts"]
            if "companies_done" in evt:
                _RUN_STATE["companies_done"] = evt["companies_done"]
            if "companies_total" in evt:
                _RUN_STATE["companies_total"] = evt["companies_total"]
            if "jobs_found" in evt:
                _RUN_STATE["jobs_found"] = evt["jobs_found"]
            icon = "✓" if ("postings" in msg or "Done" in msg or "Discovered" in msg) else "⟳"
            _append_log(msg, icon=icon)

        res = await run_job_search(
            criteria=criteria,
            send_email=req.send_email,
            email_to=req.email_to or None,
            event_cb=_on_event,
            db=db,
            hr_db=hr_db,
        )
        _RUN_STATE["last_result"] = res
        _RUN_STATE["percent"] = 100
        _RUN_STATE["phase"] = "Completed"
        _RUN_STATE["elapsed_seconds"] = round(time.monotonic() - _RUN_STATE["started_at"], 1)
        _RUN_STATE["status"] = f"Completed: {res['matched_count']} fresh India jobs exported."
        _append_log(f"Exported {res['matched_count']} matched India jobs to Excel.", "✓")
    except Exception as exc:
        _RUN_STATE["error"] = str(exc)
        _RUN_STATE["phase"] = "Error"
        _RUN_STATE["status"] = f"Search failed: {exc}"
        _append_log(f"Error: {exc}", "✕")
    finally:
        _RUN_STATE["running"] = False


@app.post("/api/search")
async def api_search(req: SearchRequest) -> JSONResponse:
    if _RUN_STATE["running"]:
        raise HTTPException(status_code=409, detail="A job search is already running.")
    asyncio.create_task(_background_search(req))
    return JSONResponse({"started": True})


@app.get("/api/status")
async def api_status() -> JSONResponse:
    if _RUN_STATE["running"] and _RUN_STATE["started_at"]:
        _RUN_STATE["elapsed_seconds"] = round(time.monotonic() - _RUN_STATE["started_at"], 1)
    return JSONResponse(_RUN_STATE)


@app.get("/api/download-latest")
async def api_download_latest() -> FileResponse:
    latest = DEFAULT_OUTPUT_DIR / "latest_india_jobs.xlsx"
    if not latest.exists():
        raise HTTPException(status_code=404, detail="No Excel report generated yet.")
    return FileResponse(
        path=str(latest),
        filename="latest_india_jobs.xlsx",
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def _get_portal_worker(portal: Literal["naukri", "hirist"]):
    return naukri_worker if portal == "naukri" else hirist_worker


@app.get("/api/jobs")
async def api_list_jobs(
    match_status: str = "",
    source: str = "",
    search: str = "",
    limit: int = 300,
) -> JSONResponse:
    rows = db.query_jobs_by_category(
        match_status=match_status or None,
        source_filter=source,
        search=search,
        limit=min(max(limit, 1), 1000),
    )
    return JSONResponse({"jobs": rows, "stats": db.get_stats()})


@app.get("/api/auto-apply/status")
async def api_auto_apply_status() -> JSONResponse:
    return JSONResponse(auto_apply_worker.status_snapshot())


@app.post("/api/auto-apply/upload-and-start")
async def api_auto_apply_upload(file: UploadFile = File(...)) -> JSONResponse:
    suffix = Path(file.filename or "jobs.xlsx").suffix.lower()
    if suffix not in {".xlsx", ".csv"}:
        raise HTTPException(status_code=400, detail="Upload an .xlsx or .csv file containing job URLs.")
    tmp_path = BASE_DIR / "data" / "cache" / f"auto_apply_{Path(file.filename or 'jobs.xlsx').name}"
    tmp_path.parent.mkdir(parents=True, exist_ok=True)
    with tmp_path.open("wb") as out:
        shutil.copyfileobj(file.file, out)
    try:
        snapshot = auto_apply_worker.start_from_file(tmp_path)
        return JSONResponse(snapshot)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@app.post("/api/auto-apply/answer")
async def api_auto_apply_answer(req: AutoApplyAnswerRequest) -> JSONResponse:
    return JSONResponse(auto_apply_worker.submit_answers(req.answers))


@app.post("/api/auto-apply/skip")
async def api_auto_apply_skip() -> JSONResponse:
    return JSONResponse(auto_apply_worker.skip_current_job())


@app.post("/api/auto-apply/stop")
async def api_auto_apply_stop() -> JSONResponse:
    return JSONResponse(await auto_apply_worker.stop())


@app.get("/api/auto-apply/download-latest")
async def api_auto_apply_download_latest() -> FileResponse:
    latest = DEFAULT_OUTPUT_DIR / "latest_auto_apply_status.xlsx"
    if not latest.exists():
        raise HTTPException(status_code=404, detail="No Auto-Apply status Excel generated yet.")
    return FileResponse(
        path=str(latest),
        filename="latest_auto_apply_status.xlsx",
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@app.get("/api/{portal}/status")
async def api_portal_status(portal: Literal["naukri", "hirist"]) -> JSONResponse:
    return JSONResponse(_get_portal_worker(portal).status_snapshot())


@app.post("/api/{portal}/open-login")
async def api_portal_open_login(portal: Literal["naukri", "hirist"]) -> JSONResponse:
    try:
        return JSONResponse(await _get_portal_worker(portal).open_login_window())
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/{portal}/send-otp")
async def api_portal_send_otp(portal: Literal["naukri", "hirist"], req: NaukriMobileRequest) -> JSONResponse:
    return JSONResponse(await _get_portal_worker(portal).request_mobile_otp(req.mobile))


@app.post("/api/{portal}/submit-otp")
async def api_portal_submit_otp(portal: Literal["naukri", "hirist"], req: NaukriOtpRequest) -> JSONResponse:
    return JSONResponse(await _get_portal_worker(portal).submit_otp(req.otp))


@app.post("/api/{portal}/import-cookies")
async def api_portal_import_cookies(portal: Literal["naukri", "hirist"], req: NaukriCookiesRequest) -> JSONResponse:
    return JSONResponse(await _get_portal_worker(portal).import_cookies(req.cookies))


@app.post("/api/{portal}/test-access")
async def api_portal_test_access(portal: Literal["naukri", "hirist"]) -> JSONResponse:
    return JSONResponse(await _get_portal_worker(portal).test_account_access())


@app.post("/api/{portal}/start")
async def api_portal_start(portal: Literal["naukri", "hirist"], req: SearchRequest) -> JSONResponse:
    worker = _get_portal_worker(portal)
    if not worker.account_accessible:
        label = "Naukri" if portal == "naukri" else "Hirist.tech"
        raise HTTPException(
            status_code=400,
            detail=f"Please log in to {label} (Send OTP + Verify OTP, or Test Account Access) first.",
        )
    profile = _request_to_profile(req)
    save_profile(profile)
    criteria = _profile_to_criteria(profile)
    return JSONResponse(worker.start_background_search(criteria))


@app.post("/api/{portal}/stop")
async def api_portal_stop(portal: Literal["naukri", "hirist"], req: SearchRequest) -> JSONResponse:
    profile = _request_to_profile(req)
    save_profile(profile)
    criteria = _profile_to_criteria(profile)
    return JSONResponse(await _get_portal_worker(portal).stop_and_export(criteria))


@app.get("/api/{portal}/download-latest")
async def api_portal_download_latest(portal: Literal["naukri", "hirist"]) -> FileResponse:
    worker = _get_portal_worker(portal)
    latest = DEFAULT_OUTPUT_DIR / worker.LATEST_FILENAME
    if not latest.exists():
        raise HTTPException(status_code=404, detail=f"No {worker.PORTAL_NAME} Excel report generated yet.")
    return FileResponse(
        path=str(latest),
        filename=worker.LATEST_FILENAME,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@app.get("/api/hr-contacts")
async def api_list_hr_contacts(limit: int = 250, search: str = "", profile: str = "") -> JSONResponse:
    contacts = hr_db.list_hr_contacts(limit=min(limit, 1000), search=search, profile=profile)
    return JSONResponse(
        {
            "contacts": contacts,
            "profiles": hr_db.get_distinct_profiles(),
            "stats": hr_db.get_stats(),
        }
    )


@app.get("/api/hr-contacts/download")
async def api_download_hr_contacts(search: str = "", profile: str = "") -> FileResponse:
    rows = hr_db.list_hr_contacts(limit=5000, search=search, profile=profile)
    out_file = export_hr_contacts_to_excel(rows, output_dir=DEFAULT_OUTPUT_DIR)
    return FileResponse(
        path=str(out_file),
        filename="latest_naukri_hr_contacts.xlsx",
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
