# DFU Analyser — Production Deployment & Architecture Guide

> **Audience:** Developer / DevOps / AI Assistant deploying this repository (`DFU-project-main`) on a free-tier stack.
> **Last fact-checked:** December 2026 against current cloud free-tier limits.

---

## 1. Application Resource Profile (Read Before Picking a Host)

* **App Stack:** FastAPI + Uvicorn (HTTP + WebSockets at `/ws/chat`) serving static React (CDN Babel JSX) from `static/`.
* **ML Weights Included (`ml model/`):**
  * `best_model1.pth` (~246 MB) — U-Net++ (EfficientNet-B4), shared by Phase 1 & Phase 2
  * `best_tissue_model.pth` (~246 MB) — U-Net++ 4-class tissue segmentation (Phase 2)
  * `best_wagner_model.pth` (~212 MB) — EfficientNet-B4 Wagner classifier (Phase 2)
  * **Total model weights:** ~704 MB on disk; **~1.5–2.5 GB RAM** when all 3 PyTorch models are loaded.
* **Persistent Disk Needed:**
  * `UPLOAD_DIR` (`./uploads`) — raw uploaded patient photos
  * `ARTIFACT_DIR` (`./uploads/artifacts`) — compressed `.webp` overlays/masks/tissue maps
  * `LICENSE_DIR` (`./licenses`) — doctor license certificates
  * *(Note: Database uses `DATABASE_URL`; use external PostgreSQL so user/visit records survive container restarts.)*

---

## 2. Verified Free-Tier Platform Reality Check (2026)

| Platform | Free RAM / Compute Limit | Can Run Full PyTorch (3 Models)? | Key Caveats |
| :--- | :--- | :--- | :--- |
| **Hugging Face Spaces** | CPU Basic = 2 vCPU / 16 GB RAM ($0/hr hardware) | **Not on a free account** | Creating/running **Docker Spaces** requires a paid **HF PRO ($9/mo)** or Team plan; free accounts are limited to Static HTML / limited ZeroGPU spaces. |
| **Render (Free Web)** | **512 MB RAM**, 0.1 CPU | **No (OOM crash)** | Sleeps after 15 min idle; Render Free Postgres expires after 30 days. |
| **Koyeb (Free Eco)** | **512 MB RAM**, 0.1 vCPU | **No (OOM crash)** | Sleeps after 1 hr idle; 2–2.5 GB SSD. |
| **Railway (Free)** | **512 MB RAM** / service | **No (OOM crash)** | $1–$5/mo usage credit; sleeps after 5–10 min idle. |
| **Fly.io (Free)** | **256 MB RAM** / Machine | **No (OOM crash)** | $5/mo credit; card required after initial trial. |
| **Oracle Cloud Always Free** | **2 OCPUs, 12 GB RAM** (Ampere A1) | **Yes (Recommended)** | Updated from 24 GB to **12 GB RAM** in mid-2026; card verification required; idle VMs (<20% CPU for 7 days) may be reclaimed unless active/PAYG. |
| **Google Cloud Run** | Up to **32 GiB RAM** container; **360,000 GiB-s/mo** + **180,000 vCPU-s/mo** free | **Yes (with caveats)** | At 4 GiB RAM, 360k GiB-s = ~25 hrs/mo active request time free; ephemeral disk (images wiped on scale-to-zero unless using GCS/volume). |
| **Neon PostgreSQL (Free)** | **1 GB storage/project**, **100 CU-hrs/mo** | **Recommended DB** | No credit card required; scales to zero after 5 min idle (~few hundred ms cold start). |
| **Modal (Starter Free)** | **$30/mo free compute credits** | **Yes (ML Worker)** | Ideal if offloading ML inference to Modal and hosting the lightweight API/UI (without PyTorch) on Render/Koyeb 512 MB free tier. |

---

## 3. Environment Variables Reference

Create a `.env` file locally (never commit it) or configure these as **Secrets / Environment Variables** on your host:

```env
# PostgreSQL connection string (Neon free tier)
DATABASE_URL=postgresql://USER:PASSWORD@HOST/DBNAME?sslmode=require

# Strong random secrets (REQUIRED in production)
JWT_SECRET=<generate-with-openssl-rand-hex-32>
ADMIN_KEY=<generate-strong-master-admin-key>
ADMIN_INVITE_KEY=<generate-separate-invite-key-for-admin-signup>

# Public domain(s) allowed by CORS (no trailing slash)
ALLOWED_ORIGINS=https://your-domain-or-host.example

# Google Sign-In OAuth 2.0 Web Client ID (from Google Cloud Console)
GOOGLE_CLIENT_ID=<your-id>.apps.googleusercontent.com

# Storage paths (point to persistent disk/volume if available)
UPLOAD_DIR=/app/uploads
ARTIFACT_DIR=/app/uploads/artifacts
LICENSE_DIR=/app/licenses

# Optional SMTP email notifications (common platform sender, e.g. Gmail + 16-char App Password)
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=dfuplatform.noreply@gmail.com
SMTP_PASS=<16-char-app-password-or-smtp-secret>
FROM_EMAIL=dfuplatform.noreply@gmail.com
```
*(Emails send as `DFU Analyser <FROM_EMAIL>` for doctor approvals/revocations, scan uploads, scan reviews/mask confirmations, and chat messages. Leave `SMTP_HOST`/`SMTP_USER`/`SMTP_PASS` blank to disable emails without crashing.)*

---

## 4. Deployment Method A (Recommended 100% Free Full-Stack): Oracle Cloud Always Free + Neon + Caddy HTTPS

This runs the **entire app + all 3 PyTorch models + persistent uploads + WebSockets (`wss://`)** for **$0/month**.

### Step 1: Create Free PostgreSQL on Neon
1. Sign up at [neon.tech](https://neon.tech) (no credit card required).
2. Create a project and copy the **Connection String** (`postgresql://...`).

### Step 2: Provision Oracle Cloud Always Free VM
1. Create an Oracle Cloud Free Tier account at [cloud.oracle.com](https://www.oracle.com/cloud/free/).
2. Create a Compute Instance:
   * **Image:** Ubuntu 22.04 or 24.04 (ARM / aarch64)
   * **Shape:** `VM.Standard.A1.Flex` — **2 OCPUs, 12 GB RAM** (fits within the current 2 OCPU / 12 GB Always Free cap)
   * **Boot Volume:** 50–100 GB (Always Free includes up to 200 GB total block volume)
3. Open **Ingress Rules** in your VCN Security List (and `ufw` on Ubuntu if enabled) for TCP ports **80** and **443** (for HTTPS/WSS via Caddy).

### Step 3: Run App via Docker + Caddy (Automatic HTTPS & `wss://`)
SSH into your Ubuntu VM and install Docker & Docker Compose:
```bash
sudo apt-get update && sudo apt-get install -y docker.io docker-compose-v2 git
sudo usermod -aG docker $USER
# log out and back in so docker group applies
```

Copy/clone your `DFU-project-main` folder onto the VM (making sure `ml model/best_model1.pth`, `best_tissue_model.pth`, `best_wagner_model.pth` are present), create `.env` from Section 3, and create a `docker-compose.yml` + `Caddyfile`:

**`Caddyfile`** (replace `dfu.yourdomain.com` with your domain or nip.io/sslip.io hostname pointing to the VM's public IP):
```caddy
dfu.yourdomain.com {
    reverse_proxy app:7860
}
```

**`docker-compose.yml`:**
```yaml
services:
  app:
    build: .
    env_file: .env
    volumes:
      - ./data/uploads:/app/uploads
      - ./data/licenses:/app/licenses
    restart: unless-stopped

  caddy:
    image: caddy:2-alpine
    ports:
      - "80:80"
      - "443:443"
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - caddy_data:/data
      - caddy_config:/config
    depends_on:
      - app
    restart: unless-stopped

volumes:
  caddy_data:
  caddy_config:
```

Start in production:
```bash
docker compose up -d --build
```
Check `https://dfu.yourdomain.com/health` -> should return `{"status":"ok"}`.

---

## 5. Deployment Method B (Serverless Container, Scales to Zero): Google Cloud Run + Neon

Use this if you don't want to manage a Linux VM and expect low-to-moderate traffic (within Cloud Run's **360,000 GiB-s/month** Always Free allowance — ~25 hours/month of active request processing at 4 GiB RAM).

> **Important:** Cloud Run's local filesystem is ephemeral (wiped when instances scale to zero). For real public users, modify `visits_router.py` and `auth_router.py` to store `uploads/`, `artifacts/`, and `licenses/` in **Google Cloud Storage** or **Cloudflare R2** (10 GB/mo free) instead of local disk.

```bash
# 1. Authenticate gcloud & set project
gcloud auth login
gcloud config set project YOUR_GCP_PROJECT_ID

# 2. Build & deploy directly from Dockerfile (us-central1 supports Always Free tier)
gcloud run deploy dfu-analyser \
  --source . \
  --region us-central1 \
  --allow-unauthenticated \
  --port 7860 \
  --memory 4Gi \
  --cpu 2 \
  --timeout 300 \
  --set-env-vars "DATABASE_URL=postgresql://...,JWT_SECRET=...,ADMIN_KEY=...,ADMIN_INVITE_KEY=...,GOOGLE_CLIENT_ID=...,ALLOWED_ORIGINS=https://YOUR_SERVICE_URL"
```

---

## 6. Deployment Method C (512 MB Free PaaS like Render / Koyeb — Requires Code Adjustment)

Because Render Free / Koyeb Free only provide **512 MB RAM**, you **cannot** load `torch` + 3 `.pth` models inside the web container. You have two ways to fit into 512 MB:

1. **Full Phase 1 + Phase 2 via Split Compute (Recommended if using Render/Koyeb):**
   * Deploy the **ML inference** functions (`app/inference.py` & `app/inference2.py`) on **Modal** (`$30/mo` free compute credits, scales to zero).
   * Remove `torch`, `torchvision`, `segmentation-models-pytorch`, `timm`, `albumentations` from the web server's `requirements.txt` and have `visits_router.py` call your Modal endpoint over HTTPS.
   * Deploy the lightweight FastAPI + WebSocket + React server on **Render Free** or **Koyeb Free** (`512 MB RAM`) + **Neon Free PostgreSQL**.
2. **Lightweight ONNX-Only Mode (Phase 1 Only):**
   * Set `DFU_MODEL=ml model/dfu_model_fp16.onnx` (41 MB) using `onnxruntime`, disable Phase 2 in the UI/router, and remove PyTorch packages from `requirements.txt` so the whole app runs in `< 350 MB RAM` on Render/Koyeb Free.

---

## 7. Google OAuth Production Setup Checklist

1. Open [Google Cloud Console → Credentials](https://console.cloud.google.com/apis/credentials).
2. Edit your **OAuth 2.0 Web Client ID** (`GOOGLE_CLIENT_ID`).
3. Under **Authorized JavaScript origins**, add your exact live `https://` origin (e.g. `https://dfu.yourdomain.com`, no trailing slash).
4. In **Google Auth Platform → Audience**:
   * While in **Testing** mode, add test Gmail users under **Test users**, OR click **Publish App** so any public Gmail user can sign in.

---

## 8. Database Schema & Image Storage Architecture (Production Guidance)

* **Keep the relational PostgreSQL schema (`app/models.py`):** Images are already stored **outside database rows** (`Visit.image_path`, `Doctor.license_doc_path`, and `VisitImage` storing `path:<file>.webp` compressed artifacts), while the DB holds compact text metadata and JSON feature metrics.
* **Persistent disk vs. Object Storage:**
  * On **Method A (Oracle VM + Docker volumes)**, `./data/uploads` and `./data/licenses` persist on disk across container restarts.
  * On **ephemeral hosts (Cloud Run, Render, Koyeb)**, local folders wipe on sleep/redeploy — store uploads, `.webp` artifacts, and doctor license files in **Cloudflare R2** (10 GB/mo free, S3-compatible) or **Supabase Storage** instead of local disk (using `r2:<key>` in the existing string columns requires zero SQL schema changes).
* **Scaling tip:** Cap uploaded wound image dimensions (e.g., 1280px max edge) and, once traffic grows, serve `VisitImage` artifacts via URL/signed object-storage URLs instead of returning base64 inside `GET /visits/history`, and add **Alembic** migrations before modifying live tables.

---

## 9. Post-Deployment Verification Checklist

1. **Health & DB:** `GET /health` returns `200 {"status": "ok"}`.
2. **Multi-Admin & Verification Chat:** Open `https://<domain>/?admin=1`, register an admin account under **New Admin** using **`ADMIN_INVITE_KEY`** (confirm `ADMIN_KEY` is rejected there and only unlocks **Key Only**), message a pending doctor, confirm the doctor only sees the messaging admin in **Messages → Admin Verification**, and approve the doctor (plus test **View License** modal).
3. **SMTP Platform Emails (if configured):** Approve a doctor, upload a scan, review/confirm a mask, and send a chat message -> confirm role-specific `DFU Analyser` HTML emails arrive cleanly.
4. **Google Sign-In:** Verify **Continue with Google** opens the Google chooser and completes Patient/Doctor onboarding cleanly.
5. **HTTPS + WebSockets:** Open DevTools Console on Patient/Doctor/Admin **Messages** and confirm `wss://<domain>/ws/chat` connects with no mixed-content errors, and online/offline presence toggles properly.
6. **ML Inference & Persistence:** Upload a wound photo, verify both **ML Pipeline** and **Heuristic** tabs work, restart the container (`docker compose restart`), and confirm the visit, `.webp` artifacts, and DB records remain intact.
