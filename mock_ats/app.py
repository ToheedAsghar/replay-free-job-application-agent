"""Mock ATS (variant A): local Greenhouse-like application form.

Run with: uvicorn mock_ats.app:app

The POST handler is the **full-submit path** — the only place Submit is ever
clicked in this project (real domains are fill-only; BrowserSession's hard
Submit block enforces that). A successful POST returns the ``received`` signal
that the shared success gate maps onto in mock mode (Task 6).
"""

from __future__ import annotations

from fastapi import FastAPI, File, Form, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse

from mock_ats.dropdowns import dropdowns_html

app = FastAPI(title="Mock ATS (variant A)")
app.state.submissions = []  # readable before any POST — no lazy init

REQUIRED_FIELDS = (
    "full_name",
    "email",
    "phone",
    "city",
    "resume",
    "work_authorization",
    "why_this_role",
)

FORM_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Apply — Mock ATS</title></head>
<body>
<main>
  <h1>Apply for the role</h1>
  <form action="/" method="post" enctype="multipart/form-data">
    <label for="full_name">Full name</label>
    <input id="full_name" name="full_name" type="text" required>

    <label for="email">Email</label>
    <input id="email" name="email" type="email" required>

    <label for="phone">Phone</label>
    <input id="phone" name="phone" type="tel" required>

    <label for="city">City</label>
    <input id="city" name="city" type="text" required>

    <label for="resume">Resume</label>
    <input id="resume" name="resume" type="file" accept=".pdf,.doc,.docx" required>

    <fieldset>
      <legend>Are you authorized to work in the United States?</legend>
      <label><input type="radio" name="work_authorization" value="Yes" required> Yes</label>
      <label><input type="radio" name="work_authorization" value="No"> No</label>
    </fieldset>

    <label for="why_this_role">Why do you want to work here?</label>
    <textarea id="why_this_role" name="why_this_role" rows="5" required></textarea>

    <button type="submit">Submit application</button>
  </form>
</main>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def get_form() -> str:
    """Serve the fillable application form."""
    return FORM_HTML


@app.get("/dropdowns", response_class=HTMLResponse)
def get_dropdowns(extra: int = 0) -> str:
    """Phase 5 fixture: react-select-style custom dropdowns (fill-only; nothing is posted)."""
    return dropdowns_html(extra=bool(extra))


@app.post("/")
def submit(
    full_name: str | None = Form(None),
    email: str | None = Form(None),
    phone: str | None = Form(None),
    city: str | None = Form(None),
    resume: UploadFile | None = File(None),
    work_authorization: str | None = Form(None),
    why_this_role: str | None = Form(None),
):
    """Full-submit path: record the application and return the `received` signal.

    Incomplete submissions are rejected with 422 and a `missing` list; nothing
    is recorded. Completeness is the only check here — field correctness is the
    agent's job (V2 read-back), not the mock's.
    """
    values: dict[str, str | None] = {
        "full_name": full_name,
        "email": email,
        "phone": phone,
        "city": city,
        "resume": resume.filename if resume is not None else None,
        "work_authorization": work_authorization,
        "why_this_role": why_this_role,
    }
    # whitespace-only counts as empty — browsers can submit "   " or an empty filename
    values = {name: (value.strip() if isinstance(value, str) else value) for name, value in values.items()}
    missing = [name for name in REQUIRED_FIELDS if not values[name]]
    if missing:
        return JSONResponse(status_code=422, content={"status": "rejected", "missing": missing})
    app.state.submissions.append(values)
    return {"status": "received"}
