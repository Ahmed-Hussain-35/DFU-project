# DFU Analyser

**Live Deployment:** [https://dfu-project-rpno.onrender.com/](https://dfu-project-rpno.onrender.com/) (Admin Console: [https://dfu-project-rpno.onrender.com/?admin=1](https://dfu-project-rpno.onrender.com/?admin=1))
*(Hosted on Render; initial cold-start requests after inactivity may take ~30–60 seconds to wake up.)*

DFU Analyser is a web-based diabetic foot ulcer (DFU) monitoring and clinician review platform. Patients upload wound photographs to get automated segmentation, tissue breakdown, and severity estimates, while verified clinicians review scans, confirm masks, track wound progression across visits, and communicate with patients in real time.

This started as a standalone segmentation script and was built out into a three-role clinical workflow (Patient, Clinician, and Admin) using FastAPI, SQLAlchemy, WebSockets, and a modular React frontend.

---

## Key Features

### Dual Analysis Pipelines
- **Phase 1 (Heuristic + Segmentation):** U-Net++ (EfficientNet-B4 encoder, PyTorch or ONNX) ulcer segmentation paired with colour/texture heuristics for redness, necrosis, pus, swelling, irregularity, and size rating, plus a 30-day healing/worsening simulation.
- **Phase 2 (Multi-Model ML Pipeline):** Three PyTorch models running together — ulcer segmentation (`best_model1.pth`), 4-class tissue segmentation (`best_tissue_model.pth`: background, granulation, slough, necrosis), and a 4-class Wagner grade classifier (`best_wagner_model.pth`).
- **Pre-Inference Quality Check:** Flags dark, blurry, or undersized images before storing results so poor photos are surfaced clearly to both patient and clinician.

### Patient Portal
- Account registration and sign-in via email/password or Google OAuth (`GOOGLE_CLIENT_ID`).
- Pick a verified clinician during signup or switch/assign later; switching doctors keeps previous consultations and notes archived read-only for the prior clinician.
- Dynamic toggle between ML Pipeline and Heuristic results, full visit history with short public case IDs, browser Back/Forward URL navigation (`?tab=`, `?visit=`), and live chat with unread counts and clinician online/offline presence.

### Clinician (Doctor) Portal
- Clinicians register with medical license details and a certificate upload (JPG, PNG, WEBP, or PDF), or upload/update their certificate later from the pending-approval banner.
- Queue stacked by recent patient activity, searchable patient directory with a sorted visit-history modal, scan review with mask confirmation (`Approved / Confirmed` or `Flagged`), and a Clinical Progression studio supporting both saved-visit comparison (dropdown or pasted visit ID) and direct side-by-side photo upload comparison/simulation (with a **Clear** reset button).
- Real-time chat with assigned patients, plus private admin verification threads that appear only when an administrator messages that clinician.

### Admin Console (`/?admin=1`)
- Supports multiple individual admin accounts (`POST /admin/register` protected by `ADMIN_INVITE_KEY`) as well as master-key unlock (`ADMIN_KEY`).
- Review pending and verified clinicians, preview uploaded license documents in an in-app modal (images and PDFs), message applicants directly before deciding, and approve or revoke clinician accounts.

### Automated Platform Email Alerts (Optional SMTP)
- When configured via `.env`, sends role-tailored HTML and plain-text notifications from a single platform sender for new scan uploads, clinician scan reviews and mask confirmations, doctor approval/revocation updates, and incoming chat messages.
- If SMTP variables are left blank, email delivery skips cleanly without affecting app startup.

---

## Project Layout

```text
app/
  main.py                  FastAPI entry point, CORS, security headers, rate limits
  models.py                SQLAlchemy ORM models (SQLite default, PostgreSQL via DATABASE_URL)
  auth.py                  Password hashing (bcrypt), JWT auth, role dependencies
  email_utils.py           SMTP sender and role-specific HTML/text email builder
  inference.py             Phase 1 segmentation, heuristics, and progression simulation
  inference2.py            Phase 2 multi-model ulcer, tissue, and Wagner pipeline
  routers/
    auth_router.py         Registration, login, Google OAuth, license upload, doctor switching
    visits_router.py       Scan uploads, visit history, doctor queue/review, comparisons
    messages_router.py     REST threads, read receipts, unread summaries (patient/doctor/admin)
    ws_router.py           WebSocket live chat and online presence tracking
    admin_router.py        Multi-admin auth, team list, clinician verification actions
static/
  index.html               App shell loading modular CSS and React JSX components
  css/                     Theme styles (styles.css) and motion rules (motion.css)
  js/components/           PatientView, DoctorView, AdminPanel, ChatPanel, ProgressionPanel, AuthForm
  js/hooks/                Client auth state hook (useAuth.jsx)
tests/
  test_api.py              End-to-end API, IDOR, WebSocket, multi-admin, and SMTP test suite
.env.example               Environment variable template
DEPLOY.md                  Deployment guide (Neon Postgres, Oracle Cloud, Cloud Run, storage notes)
Dockerfile                 Container definition
requirements.txt           Python dependencies
```

---

## Running Locally

### 1. Create a virtual environment and install dependencies

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. Add the model weights

Place the trained weights inside the `ml model/` folder in the project root:
- `ml model/best_model1.pth`
- `ml model/best_tissue_model.pth`
- `ml model/best_wagner_model.pth`

*(Model files are excluded from Git because they exceed GitHub's 100 MB file limit. For Phase 1 ONNX-only inference, set `DFU_MODEL` to an ONNX model path.)*

### 3. Configure `.env`

Copy `.env.example` to `.env` and fill in your values. For local development with SQLite, you can omit `DATABASE_URL` and the app will create `dfu_app.db` automatically:

```env
JWT_SECRET=replace-with-a-random-secret
ADMIN_KEY=replace-with-master-admin-key
ADMIN_INVITE_KEY=replace-with-separate-invite-key
GOOGLE_CLIENT_ID=

SMTP_HOST=
SMTP_PORT=587
SMTP_USER=
SMTP_PASS=
FROM_EMAIL=
```

### 4. Start the server

```powershell
.\.venv\Scripts\uvicorn.exe app.main:app --env-file .env --host 0.0.0.0 --port 8010 --reload
```

Open `http://127.0.0.1:8010` for the Patient / Clinician portal and `http://127.0.0.1:8010/?admin=1` for the Admin Console.

---

## Running Tests

The test suite uses an isolated temporary SQLite database and mocked model/SMTP calls so it does not touch local data:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

---

## Deployment

See `DEPLOY.md` for production setup instructions, including free-tier hosting considerations for PyTorch memory usage, PostgreSQL (`DATABASE_URL`), persistent/object storage for uploaded images, and Google OAuth domain configuration.

---

## Disclaimer

This software was built as a student/research project and is not a certified medical device. Predictions and visual indicators should only be used as decision-support context alongside a qualified clinician.
