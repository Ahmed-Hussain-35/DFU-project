# app/routers/visits.py
"""
Visits router — handles uploads (Phase 1 / Phase 2 / both), history,
individual visit fetch, doctor review, progression simulation, and comparison.
Merged with Cloudinary storage + Neon PostgreSQL + SMTP notifications.
"""
import base64
import ctypes
from datetime import datetime
import gc
import io
import json
import os
import traceback
from typing import Optional, Union
import urllib.request
import uuid

import cv2
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    UploadFile,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, RedirectResponse
import numpy as np
from PIL import Image
from pydantic import BaseModel
from sqlalchemy import or_
from sqlalchemy.orm import Session

from .. import inference as phase1
from .. import inference2 as phase2
from ..email_utils import build_platform_email, send_email
from ..models import Doctor, Message, Patient, User, Visit, VisitImage, get_db

try:
    from ..auth import get_current_user, require_role
except ImportError:
    from .auth_router import get_current_user, require_role

try:
    from ..cloudinary_utils import upload_base64_image, upload_image_bytes
except ImportError:
    try:
        from ..cloudinary_utils import upload_base64_image
        upload_image_bytes = None
    except ImportError:
        upload_base64_image = None
        upload_image_bytes = None

router = APIRouter(prefix="/visits", tags=["visits"])

UPLOAD_DIR = os.getenv("UPLOAD_DIR", "uploads")
ARTIFACT_DIR = os.getenv("ARTIFACT_DIR", os.path.join(UPLOAD_DIR, "artifacts"))
MAX_UPLOAD_BYTES = 15 * 1024 * 1024  # 15 MB

os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(ARTIFACT_DIR, exist_ok=True)


def _trim_memory():
    """Forces Python and glibc to immediately release unused RAM."""
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


def _iso_utc(dt: Optional[datetime]) -> Optional[str]:
    if not dt:
        return None
    s = dt.isoformat()
    return s if (s.endswith("Z") or "+" in s) else s + "Z"


def _find_patient(db: Session, ref: Union[int, str]) -> Optional[Patient]:
    ref_str = str(ref).strip()
    p = db.query(Patient).filter(Patient.public_id == ref_str).first()
    if not p and ref_str.isdigit():
        p = db.query(Patient).filter(Patient.id == int(ref_str)).first()
    return p


def _find_visit(db: Session, visit_ref: Union[int, str]) -> Optional[Visit]:
    ref_str = str(visit_ref).strip()
    v = db.query(Visit).filter(Visit.public_id == ref_str).first()
    if v:
        return v
    if ref_str.isdigit():
        return db.query(Visit).filter(Visit.id == int(ref_str)).first()
    return None


def _save_artifact_b64(
    public_id: str, kind: str, data_uri: Optional[str]
) -> Optional[str]:
    """Uploads base64 mask/overlay to Cloudinary. Falls back to local WebP if Cloudinary fails."""
    if not data_uri:
        return None

    if upload_base64_image:
        url = upload_base64_image(data_uri, folder="dfu_artifacts")
        if url:
            return url

    try:
        _, b64_part = (
            data_uri.split(",", 1) if "," in data_uri else ("", data_uri)
        )
        raw = base64.b64decode(b64_part)
        arr = np.frombuffer(raw, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is not None:
            ok, webp = cv2.imencode(
                ".webp", img, [cv2.IMWRITE_WEBP_QUALITY, 85]
            )
            if ok:
                path = os.path.join(ARTIFACT_DIR, f"{public_id}_{kind}.webp")
                with open(path, "wb") as f:
                    f.write(webp.tobytes())
                del raw, arr, img, webp
                return f"path:{path}"
        path = os.path.join(ARTIFACT_DIR, f"{public_id}_{kind}.png")
        with open(path, "wb") as f:
            f.write(raw)
        del raw, arr, img
        return f"path:{path}"
    except Exception:
        return data_uri


def _load_artifact_b64(stored: Optional[str]) -> Optional[str]:
    """Returns Cloudinary URL directly or converts local file to data-URI."""
    if not stored:
        return None
    if stored.startswith("http://") or stored.startswith("https://"):
        return stored
    if stored.startswith("path:"):
        path = stored[5:]
        if not os.path.exists(path):
            return None
        ext = os.path.splitext(path)[1].lower().lstrip(".") or "png"
        mime = "image/webp" if ext == "webp" else "image/png"
        with open(path, "rb") as f:
            return f"data:{mime};base64," + base64.b64encode(f.read()).decode()
    return stored


def _save_upload(raw_bytes: bytes, ext: str = ".jpg") -> str:
    """Uploads original wound image to Cloudinary. Falls back to local disk."""
    if upload_image_bytes:
        url = upload_image_bytes(raw_bytes, folder="dfu_originals")
        if url:
            return url
    elif upload_base64_image:
        b64 = "data:image/jpeg;base64," + base64.b64encode(raw_bytes).decode()
        url = upload_base64_image(b64, folder="dfu_originals")
        if url:
            return url

    name = f"{uuid.uuid4().hex}{ext}"
    path = os.path.join(UPLOAD_DIR, name)
    with open(path, "wb") as f:
        f.write(raw_bytes)
    return path


def _authorize_visit_access(v: Visit, user: User, write: bool = False):
    if user.role == "patient":
        if not user.patient_profile or v.patient_id != user.patient_profile.id:
            raise HTTPException(403, "Not authorized to access this visit")
    elif user.role == "doctor":
        doc = user.doctor_profile
        if not doc or not doc.is_verified:
            raise HTTPException(403, "Not authorized to access this visit")
        is_assigned = v.patient.assigned_doctor_id == doc.id
        if write:
            if not is_assigned:
                raise HTTPException(
                    403,
                    "Patient reassigned to another clinician — visit is read-only",
                )
        else:
            is_historical = v.doctor_id == doc.id or v.reviewed_by_id == user.id
            if not is_assigned and not is_historical:
                raise HTTPException(403, "Not authorized to access this visit")
    else:
        raise HTTPException(403, "Not authorized")


def _load_image(raw_bytes: bytes) -> np.ndarray:
    return np.array(Image.open(io.BytesIO(raw_bytes)).convert("RGB"))


def _visit_to_dict(v: Visit, include_images: bool = True):
    d = {
        "visit_id": v.id,
        "public_id": v.public_id,
        "created_at": _iso_utc(v.created_at),
        "phases_run": v.phases_run or "phase1",
        "patient_notes": v.patient_notes,
        "doctor_notes": v.doctor_notes,
        "review_status": v.review_status,
        "mask_confirmed": v.mask_confirmed,
        "image_quality": {
            "ok": v.image_quality_ok,
            "warnings": (
                json.loads(v.image_quality_warnings)
                if v.image_quality_warnings
                else []
            ),
        },
    }
    if v.coverage_pct is not None:
        p1_feats = json.loads(v.features_json) if v.features_json else {}
        p1_wagner = None
        try:
            necrosis = p1_feats.get("Necrosis", 0)
            pus = p1_feats.get("Pus", 0)
            coverage = v.coverage_pct or 0
            infection_score = v.infection_score or 0
            if coverage == 0:
                p1_wagner = {
                    "grade": 0,
                    "title": "Grade 0 — Pre-ulcer / At Risk",
                    "description": "No active ulcer detected. Preventive care recommended.",
                    "color": "#2ecc71",
                    "confidence": 100.0,
                }
            elif necrosis > 50 and coverage > 15:
                p1_wagner = {
                    "grade": 5,
                    "title": "Grade 5 — Extensive Gangrene",
                    "description": "Critical: extensive necrosis. Possible major amputation.",
                    "color": "#111111",
                    "confidence": 100.0,
                }
            elif necrosis > 30:
                p1_wagner = {
                    "grade": 4,
                    "title": "Grade 4 — Localized Gangrene",
                    "description": "Severe: localized necrosis. Surgical debridement needed.",
                    "color": "#c0392b",
                    "confidence": 100.0,
                }
            elif pus > 15 or infection_score > 65:
                p1_wagner = {
                    "grade": 3,
                    "title": "Grade 3 — Deep Ulcer + Abscess",
                    "description": "Deep infection with abscess. Aggressive treatment needed.",
                    "color": "#d35400",
                    "confidence": 100.0,
                }
            elif coverage > 5 or infection_score > 40:
                p1_wagner = {
                    "grade": 2,
                    "title": "Grade 2 — Deep Ulcer",
                    "description": "Ulcer extends to deeper tissues. Medical attention needed.",
                    "color": "#e67e22",
                    "confidence": 100.0,
                }
            elif coverage > 0:
                p1_wagner = {
                    "grade": 1,
                    "title": "Grade 1 — Superficial Ulcer",
                    "description": "Superficial ulcer. Standard wound care.",
                    "color": "#f1c40f",
                    "confidence": 100.0,
                }
            else:
                p1_wagner = {
                    "grade": 0,
                    "title": "Grade 0 — Pre-ulcer",
                    "description": "No active ulcer. Maintain preventive care.",
                    "color": "#2ecc71",
                    "confidence": 100.0,
                }
        except Exception:
            p1_wagner = None

        d["phase1"] = {
            "coverage_pct": v.coverage_pct,
            "severity_label": v.severity_label,
            "infection": {
                "score": v.infection_score,
                "level": v.infection_level,
                "color": v.infection_color,
                "override": v.infection_override,
                "features": p1_feats,
            },
            "features": p1_feats,
            "wagner": p1_wagner,
        }
        if include_images and v.images:
            d["phase1"]["images"] = {
                "overlay": _load_artifact_b64(v.images.overlay_b64),
                "boundary": _load_artifact_b64(v.images.boundary_b64),
                "mask": _load_artifact_b64(v.images.mask_b64),
            }

    if getattr(v, "p2_coverage_pct", None) is not None:
        p2_feats = json.loads(v.p2_features_json) if v.p2_features_json else {}
        d["phase2"] = {
            "coverage_pct": v.p2_coverage_pct,
            "severity_label": v.p2_severity_label,
            "infection": {
                "score": v.p2_infection_score,
                "level": v.p2_infection_level,
                "color": v.p2_infection_color,
                "override": v.p2_infection_override,
                "features": p2_feats,
            },
            "features": p2_feats,
            "wagner": {
                "grade": v.p2_wagner_grade,
                "confidence": v.p2_wagner_confidence,
                "title": v.p2_wagner_title,
                "description": v.p2_wagner_description,
                "color": v.p2_wagner_color,
            },
        }
        if include_images and v.images:
            d["phase2"]["images"] = {
                "overlay": _load_artifact_b64(v.images.p2_overlay_b64),
                "boundary": _load_artifact_b64(v.images.p2_boundary_b64),
                "mask": _load_artifact_b64(v.images.p2_mask_b64),
                "tissue": _load_artifact_b64(v.images.p2_tissue_b64),
            }
    return d


# =====================================================================
# UPLOAD
# =====================================================================
@router.post("/upload")
async def upload_visit(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    notes: str = Form(""),
    phases: Optional[Union[list[str], str]] = Form(None),
    user: User = Depends(require_role("patient")),
    db: Session = Depends(get_db),
):
    if not user.patient_profile:
        raise HTTPException(400, "Patient profile missing")

    raw = await file.read()
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(400, "Image file too large (max 15 MB)")

    try:
        image = _load_image(raw)
    except Exception:
        raise HTTPException(400, "Could not read image")

    # Flexible parsing for single/multiple checkboxes or strings
    wanted = set()
    if phases:
        if isinstance(phases, list):
            for item in phases:
                for sub in str(item).split(","):
                    if sub.strip() in ("phase1", "phase2"):
                        wanted.add(sub.strip())
        elif isinstance(phases, str):
            for sub in phases.split(","):
                if sub.strip() in ("phase1", "phase2"):
                    wanted.add(sub.strip())

    if not wanted:
        wanted = {"phase1", "phase2"}

    print(f"📋 Running pipelines: {wanted}")

    p1_res = p2_res = None
    errors = []

    if "phase1" in wanted:
        try:
            print("🚀 Executing Phase 1 (Heuristic Engine)...")
            p1_res = await run_in_threadpool(phase1.analyze, image)
            print("✅ Phase 1 Complete!")
        except Exception as e:
            print(f"❌ Phase 1 Error: {e}")
            traceback.print_exc()
            errors.append(f"Phase 1 failed: {e}")

    if "phase2" in wanted:
        try:
            print("🚀 Executing Phase 2 (ML Pipeline)...")
            p2_res = await run_in_threadpool(phase2.analyze, image)
            print("✅ Phase 2 Complete!")
        except Exception as e:
            print(f"❌ Phase 2 Error: {e}")
            traceback.print_exc()
            errors.append(f"Phase 2 failed: {e}")

    if not p1_res and not p2_res:
        del raw, image
        _trim_memory()
        raise HTTPException(500, "; ".join(errors) or "Analysis failed on both engines")

    # Upload original image
    uploaded_url = _save_upload(raw)

    visit = Visit(
        public_id=uuid.uuid4().hex[:8],
        patient_id=user.patient_profile.id,
        doctor_id=user.patient_profile.assigned_doctor_id,
        image_path=uploaded_url,
        patient_notes=notes,
        phases_run=",".join(sorted(wanted)),
    )

    if p1_res:
        visit.coverage_pct = p1_res["coverage_pct"]
        visit.severity_label = p1_res["severity_label"]
        visit.infection_score = p1_res["infection"]["score"]
        visit.infection_level = p1_res["infection"]["level"]
        visit.infection_color = p1_res["infection"]["color"]
        visit.infection_override = p1_res["infection"].get("override")
        visit.features_json = json.dumps(p1_res["features"])
        visit.image_quality_ok = p1_res["image_quality"]["ok"]
        visit.image_quality_warnings = json.dumps(
            p1_res["image_quality"]["warnings"]
        )

    if p2_res:
        visit.p2_coverage_pct = p2_res["coverage_pct"]
        visit.p2_severity_label = p2_res["severity_label"]
        visit.p2_infection_score = p2_res["infection"]["score"]
        visit.p2_infection_level = p2_res["infection"]["level"]
        visit.p2_infection_color = p2_res["infection"]["color"]
        visit.p2_infection_override = p2_res["infection"].get("override")
        visit.p2_features_json = json.dumps(p2_res["features"])
        w = p2_res["wagner"]
        visit.p2_wagner_grade = w["grade"]
        visit.p2_wagner_confidence = w["confidence"]
        visit.p2_wagner_title = w["title"]
        visit.p2_wagner_description = w["description"]
        visit.p2_wagner_color = w["color"]

        if not p1_res:
            q_ok, q_warn = phase1.check_image_quality(image)
            visit.image_quality_ok = q_ok
            visit.image_quality_warnings = json.dumps(q_warn)

    db.add(visit)
    db.commit()
    db.refresh(visit)

    # Save overlay/mask URLs to Cloudinary and store in Neon
    imgs = VisitImage(visit_id=visit.id)
    if p1_res:
        imgs.overlay_b64 = _save_artifact_b64(
            visit.public_id, "p1_overlay", p1_res["images"]["overlay"]
        )
        imgs.boundary_b64 = _save_artifact_b64(
            visit.public_id, "p1_boundary", p1_res["images"]["boundary"]
        )
        imgs.mask_b64 = _save_artifact_b64(
            visit.public_id, "p1_mask", p1_res["images"]["mask"]
        )

    if p2_res:
        imgs.p2_overlay_b64 = _save_artifact_b64(
            visit.public_id, "p2_overlay", p2_res["images"]["overlay"]
        )
        imgs.p2_boundary_b64 = _save_artifact_b64(
            visit.public_id, "p2_boundary", p2_res["images"]["boundary"]
        )
        imgs.p2_mask_b64 = _save_artifact_b64(
            visit.public_id, "p2_mask", p2_res["images"]["mask"]
        )
        imgs.p2_tissue_b64 = _save_artifact_b64(
            visit.public_id, "p2_tissue", p2_res["images"]["tissue"]
        )

    db.add(imgs)
    db.commit()
    db.refresh(visit)

    # Email notification to doctor
    if visit.doctor_id:
        doc = db.query(Doctor).filter(Doctor.id == visit.doctor_id).first()
        if doc and doc.user and doc.user.email:
            sev = (
                visit.p2_severity_label
                or visit.severity_label
                or "Ready for review"
            )
            cov = (
                visit.p2_coverage_pct
                if visit.p2_coverage_pct is not None
                else visit.coverage_pct
            )
            details = [
                ("Patient", user.full_name),
                ("Scan ID", f"#{visit.public_id}"),
                ("AI Severity", str(sev)),
            ]
            if cov is not None:
                details.append(("Wound Coverage", f"{cov:.2f}%"))

            plain, html_body = build_platform_email(
                title="New Patient Wound Scan Uploaded",
                greeting=f"Hello Dr. {doc.user.full_name},",
                intro=(
                    f"Your patient {user.full_name} uploaded a new diabetic"
                    " foot ulcer photograph for clinical evaluation."
                ),
                details=details,
                quote_label="Patient Notes" if notes else None,
                quote_text=notes or None,
                action_note=(
                    "Next step: Open your Clinician Portal -> Queue and review"
                    f" Case #{visit.public_id}."
                ),
            )
            background_tasks.add_task(
                send_email,
                doc.user.email,
                f"New Wound Scan (#{visit.public_id}) from {user.full_name} - DFU Analyser",
                plain,
                html_body,
            )

    out = _visit_to_dict(visit)
    if errors:
        out["partial_errors"] = errors

    del raw, image, p1_res, p2_res
    _trim_memory()

    return out


# =====================================================================
# HISTORY & FETCH
# =====================================================================
@router.get("/history")
def my_history(
    limit: int = 50,
    offset: int = 0,
    user: User = Depends(require_role("patient")),
    db: Session = Depends(get_db),
):
    if not user.patient_profile:
        return []
    limit = max(1, min(limit, 100))
    rows = (
        db.query(Visit)
        .filter(Visit.patient_id == user.patient_profile.id)
        .order_by(Visit.created_at.desc())
        .offset(max(0, offset))
        .limit(limit)
        .all()
    )
    return [
        {
            "visit_id": v.id,
            "public_id": v.public_id,
            "created_at": _iso_utc(v.created_at),
            "phases_run": v.phases_run or "phase1",
            "coverage_pct": (
                v.coverage_pct
                if v.coverage_pct is not None
                else v.p2_coverage_pct
            ),
            "severity_label": v.severity_label or v.p2_severity_label,
            "review_status": v.review_status,
        }
        for v in rows
    ]


@router.get("/doctor/patients")
def doctor_assigned_patients(
    limit: int = 100,
    offset: int = 0,
    user: User = Depends(require_role("doctor")),
    db: Session = Depends(get_db),
):
    if not user.doctor_profile:
        return []
    doc = user.doctor_profile
    limit = max(1, min(limit, 200))

    hist_visit_pids = {
        r[0]
        for r in db.query(Visit.patient_id)
        .filter(or_(Visit.doctor_id == doc.id, Visit.reviewed_by_id == user.id))
        .distinct()
        .all()
    }

    msg_uids = set()
    for s_id, r_id in db.query(Message.sender_id, Message.receiver_id).filter(
        or_(Message.sender_id == user.id, Message.receiver_id == user.id)
    ).all():
        msg_uids.add(r_id if s_id == user.id else s_id)

    pts = (
        db.query(Patient)
        .filter(
            or_(
                Patient.assigned_doctor_id == doc.id,
                Patient.id.in_(hist_visit_pids) if hist_visit_pids else False,
                Patient.user_id.in_(msg_uids) if msg_uids else False,
            )
        )
        .all()
    )

    items = []
    for p in pts:
        is_active = p.assigned_doctor_id == doc.id
        vis_visits = (
            list(p.visits)
            if is_active
            else [
                v
                for v in p.visits
                if (v.doctor_id == doc.id or v.reviewed_by_id == user.id)
            ]
        )
        vis_visits.sort(key=lambda v: v.created_at, reverse=True)
        latest_v = vis_visits[0] if vis_visits else None
        latest_v_dt = latest_v.created_at if latest_v else None
        assign_dt = p.assigned_at or p.user.created_at

        activity_candidates = [
            d
            for d in (
                latest_v_dt,
                assign_dt if is_active else None,
                p.user.created_at,
            )
            if d is not None
        ]
        anchor_dt = (
            max(activity_candidates)
            if activity_candidates
            else datetime.utcnow()
        )
        pending_cnt = sum(1 for v in vis_visits if v.review_status == "pending")

        items.append(
            (
                anchor_dt,
                {
                    "patient_id": p.public_id or str(p.id),
                    "patient_user_id": p.user_id,
                    "patient_name": p.user.full_name,
                    "email": p.user.email,
                    "visit_count": len(vis_visits),
                    "pending_count": pending_cnt,
                    "is_active_assignment": is_active,
                    "assigned_at": _iso_utc(assign_dt),
                    "latest_visit_at": _iso_utc(latest_v_dt),
                    "latest_activity_at": _iso_utc(anchor_dt),
                    "latest_visit": (
                        {
                            "visit_id": latest_v.id,
                            "public_id": latest_v.public_id,
                            "created_at": _iso_utc(latest_v.created_at),
                            "coverage_pct": (
                                latest_v.coverage_pct
                                if latest_v.coverage_pct is not None
                                else latest_v.p2_coverage_pct
                            ),
                            "severity_label": (
                                latest_v.severity_label
                                or latest_v.p2_severity_label
                            ),
                            "review_status": latest_v.review_status,
                        }
                        if latest_v
                        else None
                    ),
                },
            )
        )

    items.sort(key=lambda pair: pair[0], reverse=True)
    off = max(0, offset)
    return [row for _, row in items[off : off + limit]]


@router.get("/doctor/unassigned-patients")
def doctor_unassigned_patients(
    user: User = Depends(require_role("doctor")), db: Session = Depends(get_db)
):
    doc = user.doctor_profile
    if not doc or not doc.is_verified:
        raise HTTPException(403, "Verified doctor account required")
    pts = (
        db.query(Patient)
        .filter(Patient.assigned_doctor_id.is_(None))
        .order_by(Patient.id.desc())
        .all()
    )
    return [
        {
            "patient_id": p.public_id or str(p.id),
            "patient_user_id": p.user_id,
            "patient_name": p.user.full_name,
            "email": p.user.email,
            "created_at": _iso_utc(p.user.created_at),
            "visit_count": len(p.visits),
        }
        for p in pts
    ]


@router.post("/doctor/claim-patient/{patient_ref}")
def doctor_claim_patient(
    patient_ref: str,
    user: User = Depends(require_role("doctor")),
    db: Session = Depends(get_db),
):
    doc = user.doctor_profile
    if not doc or not doc.is_verified:
        raise HTTPException(403, "Verified doctor account required")
    p = _find_patient(db, patient_ref)
    if not p:
        raise HTTPException(404, "Patient not found")
    if p.assigned_doctor_id is not None and p.assigned_doctor_id != doc.id:
        raise HTTPException(
            400, "Patient is already assigned to another clinician"
        )
    p.assigned_doctor_id = doc.id
    p.assigned_at = datetime.utcnow()
    db.commit()
    return {"status": "assigned", "patient_id": p.public_id or str(p.id)}


@router.get("/doctor/my-patients")
def doctor_patient_visits(
    limit: int = 100,
    offset: int = 0,
    user: User = Depends(require_role("doctor")),
    db: Session = Depends(get_db),
):
    if not user.doctor_profile:
        return []
    doc = user.doctor_profile
    limit = max(1, min(limit, 200))
    rows = (
        db.query(Visit)
        .join(Patient, Visit.patient_id == Patient.id)
        .filter(
            or_(
                Patient.assigned_doctor_id == doc.id,
                Visit.doctor_id == doc.id,
                Visit.reviewed_by_id == user.id,
            )
        )
        .order_by(Visit.created_at.desc())
        .offset(max(0, offset))
        .limit(limit)
        .all()
    )
    return [
        {
            "visit_id": v.id,
            "public_id": v.public_id,
            "created_at": _iso_utc(v.created_at),
            "phases_run": v.phases_run or "phase1",
            "coverage_pct": (
                v.coverage_pct
                if v.coverage_pct is not None
                else v.p2_coverage_pct
            ),
            "severity_label": v.severity_label or v.p2_severity_label,
            "wagner_grade": v.p2_wagner_grade,
            "review_status": v.review_status,
            "patient_name": v.patient.user.full_name,
            "patient_id": v.patient.public_id or str(v.patient_id),
            "patient_user_id": v.patient.user_id,
            "is_current_patient": (v.patient.assigned_doctor_id == doc.id),
        }
        for v in rows
    ]


@router.get("/{visit_ref}")
def get_visit(
    visit_ref: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    v = _find_visit(db, visit_ref)
    if not v:
        raise HTTPException(404, "Visit not found")
    _authorize_visit_access(v, user, write=False)
    out = _visit_to_dict(v)
    out["patient_id"] = v.patient.public_id or str(v.patient_id)
    out["patient_user_id"] = v.patient.user.id
    out["can_edit"] = bool(
        user.role == "doctor"
        and user.doctor_profile
        and v.patient.assigned_doctor_id == user.doctor_profile.id
    )
    return out


@router.get("/{visit_ref}/image")
def get_visit_image(
    visit_ref: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    v = _find_visit(db, visit_ref)
    if not v:
        raise HTTPException(404, "Visit not found")
    _authorize_visit_access(v, user, write=False)
    if not v.image_path:
        raise HTTPException(404, "Original image not found")
    if v.image_path.startswith("http://") or v.image_path.startswith(
        "https://"
    ):
        return RedirectResponse(url=v.image_path)
    if not os.path.exists(v.image_path):
        raise HTTPException(404, "Original image not found on server")
    return FileResponse(v.image_path)


# =====================================================================
# DOCTOR REVIEW
# =====================================================================
class ReviewIn(BaseModel):
    doctor_notes: str = ""
    mask_confirmed: Optional[bool] = None
    review_status: str = "reviewed"


@router.post("/{visit_ref}/review")
def review_visit(
    visit_ref: str,
    body: ReviewIn,
    background_tasks: BackgroundTasks,
    user: User = Depends(require_role("doctor")),
    db: Session = Depends(get_db),
):
    v = _find_visit(db, visit_ref)
    if not v:
        raise HTTPException(404, "Visit not found")
    _authorize_visit_access(v, user, write=True)

    v.doctor_notes = body.doctor_notes
    v.mask_confirmed = body.mask_confirmed
    v.review_status = body.review_status
    v.reviewed_by_id = user.id
    v.reviewed_at = datetime.utcnow()
    db.commit()
    db.refresh(v)

    if v.patient and v.patient.user and v.patient.user.email:
        mask_label = (
            "Approved / Confirmed"
            if body.mask_confirmed is True
            else (
                "Flagged for re-check"
                if body.mask_confirmed is False
                else "Not specified"
            )
        )
        plain, html_body = build_platform_email(
            title="Your Wound Scan Review is Ready",
            greeting=f"Hello {v.patient.user.full_name},",
            intro=(
                f"Dr. {user.full_name} completed a clinical review of your"
                f" wound scan (#{v.public_id})."
            ),
            details=[
                ("Reviewing Clinician", f"Dr. {user.full_name}"),
                ("Scan ID", f"#{v.public_id}"),
                ("Review Status", str(body.review_status)),
                ("Wound Mask Status", mask_label),
            ],
            quote_label="Clinician Notes" if body.doctor_notes else None,
            quote_text=body.doctor_notes or None,
            action_note=(
                "Next step: Sign in to your Patient Portal -> History to"
                " inspect the updated review, mask confirmation, and notes (or"
                " message your doctor with questions)."
            ),
            accent="#30d158" if body.mask_confirmed is True else "#14b8a6",
        )
        background_tasks.add_task(
            send_email,
            v.patient.user.email,
            f"Scan #{v.public_id} Reviewed by Dr. {user.full_name} - DFU Analyser",
            plain,
            html_body,
        )

    return get_visit(v.public_id, user, db)


# =====================================================================
# PHASE 1 SIMULATION
# =====================================================================
@router.post("/{visit_ref}/simulate")
def simulate_progression(
    visit_ref: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    v = _find_visit(db, visit_ref)
    if not v:
        raise HTTPException(404, "Visit not found")
    _authorize_visit_access(v, user)

    try:
        raw_data = None
        if v.image_path.startswith("http://") or v.image_path.startswith(
            "https://"
        ):
            req = urllib.request.Request(
                v.image_path, headers={"User-Agent": "Mozilla/5.0"}
            )
            raw_data = urllib.request.urlopen(req).read()
            image = np.array(Image.open(io.BytesIO(raw_data)).convert("RGB"))
        elif os.path.exists(v.image_path):
            image = np.array(Image.open(v.image_path).convert("RGB"))
        else:
            raise HTTPException(404, "Image file missing on server")

        res = phase1.simulate_progression(image)

        del image
        if raw_data is not None:
            del raw_data
        _trim_memory()

        return res
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"Simulation failed: {e}")


async def _read_uploaded_rgb(upload: UploadFile) -> np.ndarray:
    raw = await upload.read()
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(400, "Image file too large (max 15 MB)")
    try:
        return _load_image(raw)
    except Exception:
        raise HTTPException(400, "Could not read image")


def _build_compare_response(phase: str, old_meta: dict, old_data: dict, new_meta: dict, new_data: dict) -> dict:
    if phase == "phase2":
        result = phase2.compare_visits(old_data, new_data)
        return {
            "phase": "phase2",
            "old_visit": {**old_meta, "data": old_data},
            "new_visit": {**new_meta, "data": new_data},
            "deltas": result["deltas"],
            "verdict": result["verdict"],
        }

    deltas = {
        "coverage_pct": {
            "old": old_data["coverage_pct"],
            "new": new_data["coverage_pct"],
            "delta": round(new_data["coverage_pct"] - old_data["coverage_pct"], 3),
        },
        "infection_score": {
            "old": old_data["infection"]["score"],
            "new": new_data["infection"]["score"],
            "delta": round(new_data["infection"]["score"] - old_data["infection"]["score"], 2),
        },
        "features": {},
    }
    for k in set(old_data["features"]) | set(new_data["features"]):
        ov = float(old_data["features"].get(k, 0) or 0)
        nv = float(new_data["features"].get(k, 0) or 0)
        deltas["features"][k] = {"old": ov, "new": nv, "delta": round(nv - ov, 2)}

    status = "DETERIORATING" if deltas["infection_score"]["delta"] > 15 else "STABLE"
    return {
        "phase": "phase1",
        "old_visit": {**old_meta, "data": old_data},
        "new_visit": {**new_meta, "data": new_data},
        "deltas": deltas,
        "verdict": {
            "status": status,
            "color": "#c0392b" if status == "DETERIORATING" else "#3498db",
            "action": "Urgent review needed." if status == "DETERIORATING" else "Continue current care.",
            "detail": "Phase 1 rule-based comparison.",
        },
    }


@router.post("/simulate-upload")
async def simulate_upload(file: UploadFile = File(...), user: User = Depends(get_current_user)):
    """Run Phase 1 30-day healing/worsening simulation directly on an uploaded image without saving a visit."""
    image = await _read_uploaded_rgb(file)
    try:
        res = await run_in_threadpool(phase1.simulate_progression, image)
        del image
        _trim_memory()
        return res
    except Exception as e:
        raise HTTPException(500, f"Simulation failed: {e}")


# =====================================================================
# TWO-VISIT COMPARISON
# =====================================================================
class CompareIn(BaseModel):
    old_visit_id: Union[int, str]
    new_visit_id: Union[int, str]
    phase: str = "phase1"


@router.post("/compare")
def compare_visits(
    body: CompareIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    old = _find_visit(db, body.old_visit_id)
    new = _find_visit(db, body.new_visit_id)
    if not old or not new:
        raise HTTPException(404, "One or both visits not found")

    _authorize_visit_access(old, user)
    _authorize_visit_access(new, user)

    if old.patient_id != new.patient_id:
        raise HTTPException(400, "Visits must belong to the same patient")

    old_d = _visit_to_dict(old)
    new_d = _visit_to_dict(new)

    if body.phase not in old_d or body.phase not in new_d:
        raise HTTPException(
            400, f"Missing {body.phase} data in one of the visits"
        )

    return _build_compare_response(
        body.phase,
        {"id": old.id, "public_id": old.public_id, "date": _iso_utc(old.created_at)},
        old_d[body.phase],
        {"id": new.id, "public_id": new.public_id, "date": _iso_utc(new.created_at)},
        new_d[body.phase],
    )


@router.post("/compare-upload")
async def compare_uploaded_photos(
    old_file: UploadFile = File(...),
    new_file: UploadFile = File(...),
    phase: str = Form("phase2"),
    user: User = Depends(get_current_user),
):
    """Compare two directly uploaded wound photos side-by-side without requiring prior saved visits."""
    if phase not in ("phase1", "phase2"):
        raise HTTPException(400, "phase must be 'phase1' or 'phase2'")
    old_img = await _read_uploaded_rgb(old_file)
    new_img = await _read_uploaded_rgb(new_file)
    runner = phase2.analyze if phase == "phase2" else phase1.analyze
    try:
        old_res = await run_in_threadpool(runner, old_img)
        new_res = await run_in_threadpool(runner, new_img)
        del old_img, new_img
        _trim_memory()
    except Exception as e:
        raise HTTPException(500, f"Comparison analysis failed: {e}")

    now_iso = _iso_utc(datetime.utcnow())
    old_name = (old_file.filename or "Older photo").strip()
    new_name = (new_file.filename or "Newer photo").strip()
    return _build_compare_response(
        phase,
        {"id": "upload-old", "public_id": None, "label": old_name, "date": now_iso},
        old_res,
        {"id": "upload-new", "public_id": None, "label": new_name, "date": now_iso},
        new_res,
    )


# """
# Visits router — handles uploads (Phase 1 / Phase 2 / both), history,
# individual visit fetch, doctor review, progression simulation, and comparison.
# Merged with Cloudinary storage + SMTP email background notifications.
# Optimized for Render 512MB RAM constraints.
# """
# import base64
# import ctypes
# from datetime import datetime
# import gc
# import io
# import json
# import os
# from typing import Optional, Union
# import urllib.request
# import uuid
# import cv2
# from fastapi import (
#     APIRouter,
#     BackgroundTasks,
#     Depends,
#     File,
#     Form,
#     HTTPException,
#     UploadFile,
# )
# from fastapi.concurrency import run_in_threadpool
# from fastapi.responses import FileResponse, RedirectResponse
# import numpy as np
# from PIL import Image
# from pydantic import BaseModel
# from sqlalchemy import or_
# from sqlalchemy.orm import Session
# from .. import inference as phase1
# from .. import inference2 as phase2
# from ..email_utils import build_platform_email, send_email
# from ..models import Doctor, Message, Patient, User, Visit, VisitImage, get_db
# try:
#     from ..auth import get_current_user, require_role
# except ImportError:
#     from .auth_router import get_current_user, require_role
# try:
#     from ..cloudinary_utils import upload_base64_image
# except ImportError:
#     upload_base64_image = None

# router = APIRouter(prefix="/visits", tags=["visits"])
# UPLOAD_DIR = os.getenv("UPLOAD_DIR", "uploads")
# ARTIFACT_DIR = os.getenv("ARTIFACT_DIR", os.path.join(UPLOAD_DIR, "artifacts"))
# MAX_UPLOAD_BYTES = 15 * 1024 * 1024  # 15 MB
# MAX_RAW_DIM = 1200

# os.makedirs(UPLOAD_DIR, exist_ok=True)
# os.makedirs(ARTIFACT_DIR, exist_ok=True)


# def _trim_memory():
#     """Forces garbage collection and releases glibc heap back to OS."""
#     gc.collect()
#     try:
#         ctypes.CDLL("libc.so.6").malloc_trim(0)
#     except Exception:
#         pass


# def _iso_utc(dt: Optional[datetime]) -> Optional[str]:
#     if not dt:
#         return None
#     s = dt.isoformat()
#     return s if (s.endswith("Z") or "+" in s) else s + "Z"


# def _find_patient(db: Session, ref: Union[int, str]) -> Optional[Patient]:
#     ref_str = str(ref).strip()
#     p = db.query(Patient).filter(Patient.public_id == ref_str).first()
#     if not p and ref_str.isdigit():
#         p = db.query(Patient).filter(Patient.id == int(ref_str)).first()
#     return p


# def _find_visit(db: Session, visit_ref: Union[int, str]) -> Optional[Visit]:
#     ref_str = str(visit_ref).strip()
#     v = db.query(Visit).filter(Visit.public_id == ref_str).first()
#     if v:
#         return v
#     if ref_str.isdigit():
#         return db.query(Visit).filter(Visit.id == int(ref_str)).first()
#     return None


# def _save_artifact_b64(
#     public_id: str, kind: str, data_uri: Optional[str]
# ) -> Optional[str]:
#     """Uploads base64 mask/overlay to Cloudinary. Falls back to local WebP if Cloudinary fails."""
#     if not data_uri:
#         return None
#     if upload_base64_image:
#         url = upload_base64_image(data_uri, folder="dfu_artifacts")
#         if url:
#             return url
#     try:
#         _, b64_part = (
#             data_uri.split(",", 1) if "," in data_uri else ("", data_uri)
#         )
#         raw = base64.b64decode(b64_part)
#         arr = np.frombuffer(raw, dtype=np.uint8)
#         img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
#         if img is not None:
#             ok, webp = cv2.imencode(
#                 ".webp", img, [cv2.IMWRITE_WEBP_QUALITY, 85]
#             )
#             if ok:
#                 path = os.path.join(ARTIFACT_DIR, f"{public_id}_{kind}.webp")
#                 with open(path, "wb") as f:
#                     f.write(webp.tobytes())
#                 return f"path:{path}"
#         path = os.path.join(ARTIFACT_DIR, f"{public_id}_{kind}.png")
#         with open(path, "wb") as f:
#             f.write(raw)
#         return f"path:{path}"
#     except Exception:
#         return data_uri


# def _load_artifact_b64(stored: Optional[str]) -> Optional[str]:
#     """Returns Cloudinary URL directly or converts local file to data-URI."""
#     if not stored:
#         return None
#     if stored.startswith("http://") or stored.startswith("https://"):
#         return stored
#     if stored.startswith("path:"):
#         path = stored[5:]
#         if not os.path.exists(path):
#             return None
#         ext = os.path.splitext(path)[1].lower().lstrip(".") or "png"
#         mime = "image/webp" if ext == "webp" else "image/png"
#         with open(path, "rb") as f:
#             return f"data:{mime};base64," + base64.b64encode(f.read()).decode()
#     return stored


# def _save_upload(raw_bytes: bytes, ext: str = ".jpg") -> str:
#     """Uploads original wound image to Cloudinary. Falls back to local disk."""
#     if upload_base64_image:
#         b64 = "data:image/jpeg;base64," + base64.b64encode(raw_bytes).decode()
#         url = upload_base64_image(b64, folder="dfu_originals")
#         del b64
#         if url:
#             return url
#     name = f"{uuid.uuid4().hex}{ext}"
#     path = os.path.join(UPLOAD_DIR, name)
#     with open(path, "wb") as f:
#         f.write(raw_bytes)
#     return path


# def _authorize_visit_access(v: Visit, user: User, write: bool = False):
#     if user.role == "patient":
#         if not user.patient_profile or v.patient_id != user.patient_profile.id:
#             raise HTTPException(403, "Not authorized to access this visit")
#     elif user.role == "doctor":
#         doc = user.doctor_profile
#         if not doc or not doc.is_verified:
#             raise HTTPException(403, "Not authorized to access this visit")
#         is_assigned = v.patient.assigned_doctor_id == doc.id
#         if write:
#             if not is_assigned:
#                 raise HTTPException(
#                     403,
#                     "Patient reassigned to another clinician — visit is read-only",
#                 )
#         else:
#             is_historical = v.doctor_id == doc.id or v.reviewed_by_id == user.id
#             if not is_assigned and not is_historical:
#                 raise HTTPException(403, "Not authorized to access this visit")
#     else:
#         raise HTTPException(403, "Not authorized")


# def _load_image(raw_bytes: bytes) -> np.ndarray:
#     pil_img = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
#     w, h = pil_img.size
#     if max(w, h) > MAX_RAW_DIM:
#         scale = MAX_RAW_DIM / max(w, h)
#         pil_img = pil_img.resize((int(w * scale), int(h * scale)), Image.BILINEAR)
#     arr = np.array(pil_img, dtype=np.uint8)
#     del pil_img
#     return arr


# def _visit_to_dict(v: Visit, include_images=True):
#     d = {
#         "visit_id": v.id,
#         "public_id": v.public_id,
#         "created_at": _iso_utc(v.created_at),
#         "phases_run": v.phases_run or "phase1",
#         "patient_notes": v.patient_notes,
#         "doctor_notes": v.doctor_notes,
#         "review_status": v.review_status,
#         "mask_confirmed": v.mask_confirmed,
#         "image_quality": {
#             "ok": v.image_quality_ok,
#             "warnings": (
#                 json.loads(v.image_quality_warnings)
#                 if v.image_quality_warnings
#                 else []
#             ),
#         },
#     }
#     if v.coverage_pct is not None:
#         p1_feats = json.loads(v.features_json) if v.features_json else {}
#         p1_wagner = None
#         try:
#             necrosis = p1_feats.get("Necrosis", 0)
#             pus = p1_feats.get("Pus", 0)
#             coverage = v.coverage_pct or 0
#             infection_score = v.infection_score or 0
#             if coverage == 0:
#                 p1_wagner = {
#                     "grade": 0,
#                     "title": "Grade 0 — Pre-ulcer / At Risk",
#                     "description": "No active ulcer detected. Preventive care recommended.",
#                     "color": "#2ecc71",
#                     "confidence": 100.0,
#                 }
#             elif necrosis > 50 and coverage > 15:
#                 p1_wagner = {
#                     "grade": 5,
#                     "title": "Grade 5 — Extensive Gangrene",
#                     "description": "Critical: extensive necrosis. Possible major amputation.",
#                     "color": "#111111",
#                     "confidence": 100.0,
#                 }
#             elif necrosis > 30:
#                 p1_wagner = {
#                     "grade": 4,
#                     "title": "Grade 4 — Localized Gangrene",
#                     "description": "Severe: localized necrosis. Surgical debridement needed.",
#                     "color": "#c0392b",
#                     "confidence": 100.0,
#                 }
#             elif pus > 15 or infection_score > 65:
#                 p1_wagner = {
#                     "grade": 3,
#                     "title": "Grade 3 — Deep Ulcer + Abscess",
#                     "description": "Deep infection with abscess. Aggressive treatment needed.",
#                     "color": "#d35400",
#                     "confidence": 100.0,
#                 }
#             elif coverage > 5 or infection_score > 40:
#                 p1_wagner = {
#                     "grade": 2,
#                     "title": "Grade 2 — Deep Ulcer",
#                     "description": "Ulcer extends to deeper tissues. Medical attention needed.",
#                     "color": "#e67e22",
#                     "confidence": 100.0,
#                 }
#             elif coverage > 0:
#                 p1_wagner = {
#                     "grade": 1,
#                     "title": "Grade 1 — Superficial Ulcer",
#                     "description": "Superficial ulcer. Standard wound care.",
#                     "color": "#f1c40f",
#                     "confidence": 100.0,
#                 }
#             else:
#                 p1_wagner = {
#                     "grade": 0,
#                     "title": "Grade 0 — Pre-ulcer",
#                     "description": "No active ulcer. Maintain preventive care.",
#                     "color": "#2ecc71",
#                     "confidence": 100.0,
#                 }
#         except Exception:
#             p1_wagner = None
#         d["phase1"] = {
#             "coverage_pct": v.coverage_pct,
#             "severity_label": v.severity_label,
#             "infection": {
#                 "score": v.infection_score,
#                 "level": v.infection_level,
#                 "color": v.infection_color,
#                 "override": v.infection_override,
#                 "features": p1_feats,
#             },
#             "features": p1_feats,
#             "wagner": p1_wagner,
#         }
#         if include_images and v.images:
#             d["phase1"]["images"] = {
#                 "overlay": _load_artifact_b64(v.images.overlay_b64),
#                 "boundary": _load_artifact_b64(v.images.boundary_b64),
#                 "mask": _load_artifact_b64(v.images.mask_b64),
#             }
#     if getattr(v, "p2_coverage_pct", None) is not None:
#         p2_feats = json.loads(v.p2_features_json) if v.p2_features_json else {}
#         d["phase2"] = {
#             "coverage_pct": v.p2_coverage_pct,
#             "severity_label": v.p2_severity_label,
#             "infection": {
#                 "score": v.p2_infection_score,
#                 "level": v.p2_infection_level,
#                 "color": v.p2_infection_color,
#                 "override": v.p2_infection_override,
#                 "features": p2_feats,
#             },
#             "features": p2_feats,
#             "wagner": {
#                 "grade": v.p2_wagner_grade,
#                 "confidence": v.p2_wagner_confidence,
#                 "title": v.p2_wagner_title,
#                 "description": v.p2_wagner_description,
#                 "color": v.p2_wagner_color,
#             },
#         }
#         if include_images and v.images:
#             d["phase2"]["images"] = {
#                 "overlay": _load_artifact_b64(v.images.p2_overlay_b64),
#                 "boundary": _load_artifact_b64(v.images.p2_boundary_b64),
#                 "mask": _load_artifact_b64(v.images.p2_mask_b64),
#                 "tissue": _load_artifact_b64(v.images.p2_tissue_b64),
#             }
#     return d


# # =====================================================================
# # UPLOAD
# # =====================================================================
# @router.post("/upload")
# async def upload_visit(
#     background_tasks: BackgroundTasks,
#     file: UploadFile = File(...),
#     notes: str = Form(""),
#     phases: str = Form("phase1"),
#     user: User = Depends(require_role("patient")),
#     db: Session = Depends(get_db),
# ):
#     if not user.patient_profile:
#         raise HTTPException(400, "Patient profile missing")
#     raw = await file.read()
#     if len(raw) > MAX_UPLOAD_BYTES:
#         raise HTTPException(400, "Image file too large (max 15 MB)")
#     try:
#         image = _load_image(raw)
#     except Exception:
#         raise HTTPException(400, "Could not read image")

#     wanted = {
#         p.strip()
#         for p in phases.split(",")
#         if p.strip() in ("phase1", "phase2")
#     } or {"phase1"}
#     p1_res = p2_res = None
#     errors = []

#     if "phase1" in wanted:
#         try:
#             p1_res = await run_in_threadpool(phase1.analyze, image)
#             _trim_memory()
#         except Exception as e:
#             errors.append(f"Phase 1 failed: {e}")

#     if "phase2" in wanted:
#         try:
#             p2_res = await run_in_threadpool(phase2.analyze, image)
#             _trim_memory()
#         except Exception as e:
#             errors.append(f"Phase 2 failed: {e}")

#     if not p1_res and not p2_res:
#         del raw, image
#         _trim_memory()
#         raise HTTPException(500, "; ".join(errors) or "Analysis failed")

#     uploaded_url = _save_upload(raw)
#     del raw

#     visit = Visit(
#         public_id=uuid.uuid4().hex[:8],
#         patient_id=user.patient_profile.id,
#         doctor_id=user.patient_profile.assigned_doctor_id,
#         image_path=uploaded_url,
#         patient_notes=notes,
#         phases_run=",".join(sorted(wanted)),
#     )
#     if p1_res:
#         visit.coverage_pct = p1_res["coverage_pct"]
#         visit.severity_label = p1_res["severity_label"]
#         visit.infection_score = p1_res["infection"]["score"]
#         visit.infection_level = p1_res["infection"]["level"]
#         visit.infection_color = p1_res["infection"]["color"]
#         visit.infection_override = p1_res["infection"].get("override")
#         visit.features_json = json.dumps(p1_res["features"])
#         visit.image_quality_ok = p1_res["image_quality"]["ok"]
#         visit.image_quality_warnings = json.dumps(
#             p1_res["image_quality"]["warnings"]
#         )
#     if p2_res:
#         visit.p2_coverage_pct = p2_res["coverage_pct"]
#         visit.p2_severity_label = p2_res["severity_label"]
#         visit.p2_infection_score = p2_res["infection"]["score"]
#         visit.p2_infection_level = p2_res["infection"]["level"]
#         visit.p2_infection_color = p2_res["infection"]["color"]
#         visit.p2_infection_override = p2_res["infection"].get("override")
#         visit.p2_features_json = json.dumps(p2_res["features"])
#         w = p2_res["wagner"]
#         visit.p2_wagner_grade = w["grade"]
#         visit.p2_wagner_confidence = w["confidence"]
#         visit.p2_wagner_title = w["title"]
#         visit.p2_wagner_description = w["description"]
#         visit.p2_wagner_color = w["color"]
#         if not p1_res:
#             q_ok, q_warn = phase1.check_image_quality(image)
#             visit.image_quality_ok = q_ok
#             visit.image_quality_warnings = json.dumps(q_warn)

#     del image
#     _trim_memory()

#     db.add(visit)
#     db.commit()
#     db.refresh(visit)

#     imgs = VisitImage(visit_id=visit.id)
#     if p1_res:
#         imgs.overlay_b64 = _save_artifact_b64(
#             visit.public_id, "p1_overlay", p1_res["images"]["overlay"]
#         )
#         imgs.boundary_b64 = _save_artifact_b64(
#             visit.public_id, "p1_boundary", p1_res["images"]["boundary"]
#         )
#         imgs.mask_b64 = _save_artifact_b64(
#             visit.public_id, "p1_mask", p1_res["images"]["mask"]
#         )
#     if p2_res:
#         imgs.p2_overlay_b64 = _save_artifact_b64(
#             visit.public_id, "p2_overlay", p2_res["images"]["overlay"]
#         )
#         imgs.p2_boundary_b64 = _save_artifact_b64(
#             visit.public_id, "p2_boundary", p2_res["images"]["boundary"]
#         )
#         imgs.p2_mask_b64 = _save_artifact_b64(
#             visit.public_id, "p2_mask", p2_res["images"]["mask"]
#         )
#         imgs.p2_tissue_b64 = _save_artifact_b64(
#             visit.public_id, "p2_tissue", p2_res["images"]["tissue"]
#         )
#     db.add(imgs)
#     db.commit()
#     db.refresh(visit)
#     _trim_memory()

#     # Email notification to assigned doctor
#     if visit.doctor_id:
#         doc = db.query(Doctor).filter(Doctor.id == visit.doctor_id).first()
#         if doc and doc.user and doc.user.email:
#             sev = (
#                 visit.p2_severity_label
#                 or visit.severity_label
#                 or "Ready for review"
#             )
#             cov = (
#                 visit.p2_coverage_pct
#                 if visit.p2_coverage_pct is not None
#                 else visit.coverage_pct
#             )
#             details = [
#                 ("Patient", user.full_name),
#                 ("Scan ID", f"#{visit.public_id}"),
#                 ("AI Severity", str(sev)),
#             ]
#             if cov is not None:
#                 details.append(("Wound Coverage", f"{cov:.2f}%"))
#             plain, html_body = build_platform_email(
#                 title="New Patient Wound Scan Uploaded",
#                 greeting=f"Hello Dr. {doc.user.full_name},",
#                 intro=(
#                     f"Your patient {user.full_name} uploaded a new diabetic"
#                     " foot ulcer photograph for clinical evaluation."
#                 ),
#                 details=details,
#                 quote_label="Patient Notes" if notes else None,
#                 quote_text=notes or None,
#                 action_note=(
#                     "Next step: Open your Clinician Portal -> Queue and review"
#                     f" Case #{visit.public_id}."
#                 ),
#             )
#             background_tasks.add_task(
#                 send_email,
#                 doc.user.email,
#                 f"New Wound Scan (#{visit.public_id}) from {user.full_name} - DFU Analyser",
#                 plain,
#                 html_body,
#             )
#     out = _visit_to_dict(visit)
#     if errors:
#         out["partial_errors"] = errors
#     return out


# # =====================================================================
# # HISTORY & FETCH
# # =====================================================================
# @router.get("/history")
# def my_history(
#     limit: int = 50,
#     offset: int = 0,
#     user: User = Depends(require_role("patient")),
#     db: Session = Depends(get_db),
# ):
#     if not user.patient_profile:
#         return []
#     limit = max(1, min(limit, 100))
#     rows = (
#         db.query(Visit)
#         .filter(Visit.patient_id == user.patient_profile.id)
#         .order_by(Visit.created_at.desc())
#         .offset(max(0, offset))
#         .limit(limit)
#         .all()
#     )
#     return [
#         {
#             "visit_id": v.id,
#             "public_id": v.public_id,
#             "created_at": _iso_utc(v.created_at),
#             "phases_run": v.phases_run or "phase1",
#             "coverage_pct": (
#                 v.coverage_pct
#                 if v.coverage_pct is not None
#                 else v.p2_coverage_pct
#             ),
#             "severity_label": v.severity_label or v.p2_severity_label,
#             "review_status": v.review_status,
#         }
#         for v in rows
#     ]


# @router.get("/doctor/patients")
# def doctor_assigned_patients(
#     limit: int = 100,
#     offset: int = 0,
#     user: User = Depends(require_role("doctor")),
#     db: Session = Depends(get_db),
# ):
#     if not user.doctor_profile:
#         return []
#     doc = user.doctor_profile
#     limit = max(1, min(limit, 200))
#     hist_visit_pids = {
#         r[0]
#         for r in db.query(Visit.patient_id)
#         .filter(or_(Visit.doctor_id == doc.id, Visit.reviewed_by_id == user.id))
#         .distinct()
#         .all()
#     }
#     msg_uids = set()
#     for s_id, r_id in db.query(Message.sender_id, Message.receiver_id).filter(
#         or_(Message.sender_id == user.id, Message.receiver_id == user.id)
#     ).all():
#         msg_uids.add(r_id if s_id == user.id else s_id)
#     pts = (
#         db.query(Patient)
#         .filter(
#             or_(
#                 Patient.assigned_doctor_id == doc.id,
#                 Patient.id.in_(hist_visit_pids) if hist_visit_pids else False,
#                 Patient.user_id.in_(msg_uids) if msg_uids else False,
#             )
#         )
#         .all()
#     )
#     items = []
#     for p in pts:
#         is_active = p.assigned_doctor_id == doc.id
#         vis_visits = (
#             list(p.visits)
#             if is_active
#             else [
#                 v
#                 for v in p.visits
#                 if (v.doctor_id == doc.id or v.reviewed_by_id == user.id)
#             ]
#         )
#         vis_visits.sort(key=lambda v: v.created_at, reverse=True)
#         latest_v = vis_visits[0] if vis_visits else None
#         latest_v_dt = latest_v.created_at if latest_v else None
#         assign_dt = p.assigned_at or p.user.created_at
#         activity_candidates = [
#             d
#             for d in (
#                 latest_v_dt,
#                 assign_dt if is_active else None,
#                 p.user.created_at,
#             )
#             if d is not None
#         ]
#         anchor_dt = (
#             max(activity_candidates)
#             if activity_candidates
#             else datetime.utcnow()
#         )
#         pending_cnt = sum(1 for v in vis_visits if v.review_status == "pending")
#         items.append(
#             (
#                 anchor_dt,
#                 {
#                     "patient_id": p.public_id or str(p.id),
#                     "patient_user_id": p.user_id,
#                     "patient_name": p.user.full_name,
#                     "email": p.user.email,
#                     "visit_count": len(vis_visits),
#                     "pending_count": pending_cnt,
#                     "is_active_assignment": is_active,
#                     "assigned_at": _iso_utc(assign_dt),
#                     "latest_visit_at": _iso_utc(latest_v_dt),
#                     "latest_activity_at": _iso_utc(anchor_dt),
#                     "latest_visit": (
#                         {
#                             "visit_id": latest_v.id,
#                             "public_id": latest_v.public_id,
#                             "created_at": _iso_utc(latest_v.created_at),
#                             "coverage_pct": (
#                                 latest_v.coverage_pct
#                                 if latest_v.coverage_pct is not None
#                                 else latest_v.p2_coverage_pct
#                             ),
#                             "severity_label": (
#                                 latest_v.severity_label
#                                 or latest_v.p2_severity_label
#                             ),
#                             "review_status": latest_v.review_status,
#                         }
#                         if latest_v
#                         else None
#                     ),
#                 },
#             )
#         )
#     items.sort(key=lambda pair: pair[0], reverse=True)
#     off = max(0, offset)
#     return [row for _, row in items[off : off + limit]]


# @router.get("/doctor/unassigned-patients")
# def doctor_unassigned_patients(
#     user: User = Depends(require_role("doctor")), db: Session = Depends(get_db)
# ):
#     doc = user.doctor_profile
#     if not doc or not doc.is_verified:
#         raise HTTPException(403, "Verified doctor account required")
#     pts = (
#         db.query(Patient)
#         .filter(Patient.assigned_doctor_id.is_(None))
#         .order_by(Patient.id.desc())
#         .all()
#     )
#     return [
#         {
#             "patient_id": p.public_id or str(p.id),
#             "patient_user_id": p.user_id,
#             "patient_name": p.user.full_name,
#             "email": p.user.email,
#             "created_at": _iso_utc(p.user.created_at),
#             "visit_count": len(p.visits),
#         }
#         for p in pts
#     ]


# @router.post("/doctor/claim-patient/{patient_ref}")
# def doctor_claim_patient(
#     patient_ref: str,
#     user: User = Depends(require_role("doctor")),
#     db: Session = Depends(get_db),
# ):
#     doc = user.doctor_profile
#     if not doc or not doc.is_verified:
#         raise HTTPException(403, "Verified doctor account required")
#     p = _find_patient(db, patient_ref)
#     if not p:
#         raise HTTPException(404, "Patient not found")
#     if p.assigned_doctor_id is not None and p.assigned_doctor_id != doc.id:
#         raise HTTPException(
#             400, "Patient is already assigned to another clinician"
#         )
#     p.assigned_doctor_id = doc.id
#     p.assigned_at = datetime.utcnow()
#     db.commit()
#     return {"status": "assigned", "patient_id": p.public_id or str(p.id)}


# @router.get("/doctor/my-patients")
# def doctor_patient_visits(
#     limit: int = 100,
#     offset: int = 0,
#     user: User = Depends(require_role("doctor")),
#     db: Session = Depends(get_db),
# ):
#     if not user.doctor_profile:
#         return []
#     doc = user.doctor_profile
#     limit = max(1, min(limit, 200))
#     rows = (
#         db.query(Visit)
#         .join(Patient, Visit.patient_id == Patient.id)
#         .filter(
#             or_(
#                 Patient.assigned_doctor_id == doc.id,
#                 Visit.doctor_id == doc.id,
#                 Visit.reviewed_by_id == user.id,
#             )
#         )
#         .order_by(Visit.created_at.desc())
#         .offset(max(0, offset))
#         .limit(limit)
#         .all()
#     )
#     return [
#         {
#             "visit_id": v.id,
#             "public_id": v.public_id,
#             "created_at": _iso_utc(v.created_at),
#             "phases_run": v.phases_run or "phase1",
#             "coverage_pct": (
#                 v.coverage_pct
#                 if v.coverage_pct is not None
#                 else v.p2_coverage_pct
#             ),
#             "severity_label": v.severity_label or v.p2_severity_label,
#             "wagner_grade": v.p2_wagner_grade,
#             "review_status": v.review_status,
#             "patient_name": v.patient.user.full_name,
#             "patient_id": v.patient.public_id or str(v.patient_id),
#             "patient_user_id": v.patient.user_id,
#             "is_current_patient": (v.patient.assigned_doctor_id == doc.id),
#         }
#         for v in rows
#     ]


# @router.get("/{visit_ref}")
# def get_visit(
#     visit_ref: str,
#     user: User = Depends(get_current_user),
#     db: Session = Depends(get_db),
# ):
#     v = _find_visit(db, visit_ref)
#     if not v:
#         raise HTTPException(404, "Visit not found")
#     _authorize_visit_access(v, user, write=False)
#     out = _visit_to_dict(v)
#     out["patient_id"] = v.patient.public_id or str(v.patient_id)
#     out["patient_user_id"] = v.patient.user.id
#     out["can_edit"] = bool(
#         user.role == "doctor"
#         and user.doctor_profile
#         and v.patient.assigned_doctor_id == user.doctor_profile.id
#     )
#     return out


# @router.get("/{visit_ref}/image")
# def get_visit_image(
#     visit_ref: str,
#     user: User = Depends(get_current_user),
#     db: Session = Depends(get_db),
# ):
#     v = _find_visit(db, visit_ref)
#     if not v:
#         raise HTTPException(404, "Visit not found")
#     _authorize_visit_access(v, user, write=False)
#     if not v.image_path:
#         raise HTTPException(404, "Original image not found")
#     if v.image_path.startswith("http://") or v.image_path.startswith(
#         "https://"
#     ):
#         return RedirectResponse(url=v.image_path)
#     if not os.path.exists(v.image_path):
#         raise HTTPException(404, "Original image not found on server")
#     return FileResponse(v.image_path)


# # =====================================================================
# # DOCTOR REVIEW
# # =====================================================================
# class ReviewIn(BaseModel):
#     doctor_notes: str = ""
#     mask_confirmed: Optional[bool] = None
#     review_status: str = "reviewed"


# @router.post("/{visit_ref}/review")
# def review_visit(
#     visit_ref: str,
#     body: ReviewIn,
#     background_tasks: BackgroundTasks,
#     user: User = Depends(require_role("doctor")),
#     db: Session = Depends(get_db),
# ):
#     v = _find_visit(db, visit_ref)
#     if not v:
#         raise HTTPException(404, "Visit not found")
#     _authorize_visit_access(v, user, write=True)
#     v.doctor_notes = body.doctor_notes
#     v.mask_confirmed = body.mask_confirmed
#     v.review_status = body.review_status
#     v.reviewed_by_id = user.id
#     v.reviewed_at = datetime.utcnow()
#     db.commit()
#     db.refresh(v)
#     # Email notification to patient upon review
#     if v.patient and v.patient.user and v.patient.user.email:
#         mask_label = (
#             "Approved / Confirmed"
#             if body.mask_confirmed is True
#             else (
#                 "Flagged for re-check"
#                 if body.mask_confirmed is False
#                 else "Not specified"
#             )
#         )
#         plain, html_body = build_platform_email(
#             title="Your Wound Scan Review is Ready",
#             greeting=f"Hello {v.patient.user.full_name},",
#             intro=(
#                 f"Dr. {user.full_name} completed a clinical review of your"
#                 f" wound scan (#{v.public_id})."
#             ),
#             details=[
#                 ("Reviewing Clinician", f"Dr. {user.full_name}"),
#                 ("Scan ID", f"#{v.public_id}"),
#                 ("Review Status", str(body.review_status)),
#                 ("Wound Mask Status", mask_label),
#             ],
#             quote_label="Clinician Notes" if body.doctor_notes else None,
#             quote_text=body.doctor_notes or None,
#             action_note=(
#                 "Next step: Sign in to your Patient Portal -> History to"
#                 " inspect the updated review, mask confirmation, and notes (or"
#                 " message your doctor with questions)."
#             ),
#             accent="#30d158" if body.mask_confirmed is True else "#14b8a6",
#         )
#         background_tasks.add_task(
#             send_email,
#             v.patient.user.email,
#             f"Scan #{v.public_id} Reviewed by Dr. {user.full_name} - DFU Analyser",
#             plain,
#             html_body,
#         )
#     return get_visit(v.public_id, user, db)


# # =====================================================================
# # PHASE 1 SIMULATION
# # =====================================================================
# @router.post("/{visit_ref}/simulate")
# def simulate_progression(
#     visit_ref: str,
#     user: User = Depends(get_current_user),
#     db: Session = Depends(get_db),
# ):
#     v = _find_visit(db, visit_ref)
#     if not v:
#         raise HTTPException(404, "Visit not found")
#     _authorize_visit_access(v, user)
#     try:
#         if v.image_path.startswith("http://") or v.image_path.startswith(
#             "https://"
#         ):
#             req = urllib.request.Request(
#                 v.image_path, headers={"User-Agent": "Mozilla/5.0"}
#             )
#             raw = urllib.request.urlopen(req).read()
#             image = _load_image(raw)
#             del raw
#         elif os.path.exists(v.image_path):
#             with open(v.image_path, "rb") as f:
#                 image = _load_image(f.read())
#         else:
#             raise HTTPException(404, "Image file missing on server")

#         res = phase1.simulate_progression(image)
#         del image
#         _trim_memory()
#         return res
#     except HTTPException:
#         raise
#     except Exception as e:
#         _trim_memory()
#         raise HTTPException(500, f"Simulation failed: {e}")


# # =====================================================================
# # TWO-VISIT COMPARISON
# # =====================================================================
# class CompareIn(BaseModel):
#     old_visit_id: Union[int, str]
#     new_visit_id: Union[int, str]
#     phase: str = "phase1"


# @router.post("/compare")
# def compare_visits(
#     body: CompareIn,
#     user: User = Depends(get_current_user),
#     db: Session = Depends(get_db),
# ):
#     old = _find_visit(db, body.old_visit_id)
#     new = _find_visit(db, body.new_visit_id)
#     if not old or not new:
#         raise HTTPException(404, "One or both visits not found")
#     _authorize_visit_access(old, user)
#     _authorize_visit_access(new, user)
#     if old.patient_id != new.patient_id:
#         raise HTTPException(400, "Visits must belong to the same patient")
#     old_d = _visit_to_dict(old)
#     new_d = _visit_to_dict(new)
#     if body.phase not in old_d or body.phase not in new_d:
#         raise HTTPException(
#             400, f"Missing {body.phase} data in one of the visits"
#         )
#     if body.phase == "phase2":
#         result = phase2.compare_visits(old_d["phase2"], new_d["phase2"])
#         return {
#             "phase": "phase2",
#             "old_visit": {
#                 "id": old.id,
#                 "public_id": old.public_id,
#                 "date": _iso_utc(old.created_at),
#                 "data": old_d["phase2"],
#             },
#             "new_visit": {
#                 "id": new.id,
#                 "public_id": new.public_id,
#                 "date": _iso_utc(new.created_at),
#                 "data": new_d["phase2"],
#             },
#             "deltas": result["deltas"],
#             "verdict": result["verdict"],
#         }
#     op = old_d["phase1"]
#     np_res = new_d["phase1"]
#     deltas = {
#         "coverage_pct": {
#             "old": op["coverage_pct"],
#             "new": np_res["coverage_pct"],
#             "delta": round(np_res["coverage_pct"] - op["coverage_pct"], 3),
#         },
#         "infection_score": {
#             "old": op["infection"]["score"],
#             "new": np_res["infection"]["score"],
#             "delta": round(
#                 np_res["infection"]["score"] - op["infection"]["score"], 2
#             ),
#         },
#         "features": {},
#     }
#     for k in set(op["features"]) | set(np_res["features"]):
#         ov = float(op["features"].get(k, 0) or 0)
#         nv = float(np_res["features"].get(k, 0) or 0)
#         deltas["features"][k] = {
#             "old": ov,
#             "new": nv,
#             "delta": round(nv - ov, 2),
#         }
#     status = (
#         "DETERIORATING" if deltas["infection_score"]["delta"] > 15 else "STABLE"
#     )
#     return {
#         "phase": "phase1",
#         "old_visit": {
#             "id": old.id,
#             "public_id": old.public_id,
#             "date": _iso_utc(old.created_at),
#             "data": op,
#         },
#         "new_visit": {
#             "id": new.id,
#             "public_id": new.public_id,
#             "date": _iso_utc(new.created_at),
#             "data": np_res,
#         },
#         "deltas": deltas,
#         "verdict": {
#             "status": status,
#             "color": "#c0392b" if status == "DETERIORATING" else "#3498db",
#             "action": (
#                 "Urgent review needed."
#                 if status == "DETERIORATING"
#                 else "Continue current care."
#             ),
#             "detail": "Phase 1 rule-based comparison.",
#         },
#     }







# # """
# # Visits router — handles uploads (Phase 1 / Phase 2 / both), history,
# # individual visit fetch, doctor review, progression simulation, and comparison.
# # Merged with Cloudinary storage + SMTP email background notifications.
# # """

# # import base64
# # from datetime import datetime
# # import io
# # import json
# # import os
# # from typing import Optional, Union
# # import urllib.request
# # import uuid
# # import cv2
# # from fastapi import (
# #     APIRouter,
# #     BackgroundTasks,
# #     Depends,
# #     File,
# #     Form,
# #     HTTPException,
# #     UploadFile,
# # )
# # from fastapi.concurrency import run_in_threadpool
# # from fastapi.responses import FileResponse, RedirectResponse
# # import numpy as np
# # from PIL import Image
# # from pydantic import BaseModel
# # from sqlalchemy import or_
# # from sqlalchemy.orm import Session

# # from .. import inference as phase1
# # from .. import inference2 as phase2
# # from ..email_utils import build_platform_email, send_email
# # from ..models import Doctor, Message, Patient, User, Visit, VisitImage, get_db

# # try:
# #     from ..auth import get_current_user, require_role
# # except ImportError:
# #     from .auth_router import get_current_user, require_role

# # try:
# #     from ..cloudinary_utils import upload_base64_image
# # except ImportError:
# #     upload_base64_image = None


# # router = APIRouter(prefix="/visits", tags=["visits"])
# # UPLOAD_DIR = os.getenv("UPLOAD_DIR", "uploads")
# # ARTIFACT_DIR = os.getenv("ARTIFACT_DIR", os.path.join(UPLOAD_DIR, "artifacts"))
# # MAX_UPLOAD_BYTES = 15 * 1024 * 1024  # 15 MB
# # os.makedirs(UPLOAD_DIR, exist_ok=True)
# # os.makedirs(ARTIFACT_DIR, exist_ok=True)


# # def _iso_utc(dt: Optional[datetime]) -> Optional[str]:
# #     if not dt:
# #         return None
# #     s = dt.isoformat()
# #     return s if (s.endswith("Z") or "+" in s) else s + "Z"


# # def _find_patient(db: Session, ref: Union[int, str]) -> Optional[Patient]:
# #     ref_str = str(ref).strip()
# #     p = db.query(Patient).filter(Patient.public_id == ref_str).first()
# #     if not p and ref_str.isdigit():
# #         p = db.query(Patient).filter(Patient.id == int(ref_str)).first()
# #     return p


# # def _find_visit(db: Session, visit_ref: Union[int, str]) -> Optional[Visit]:
# #     ref_str = str(visit_ref).strip()
# #     v = db.query(Visit).filter(Visit.public_id == ref_str).first()
# #     if v:
# #         return v
# #     if ref_str.isdigit():
# #         return db.query(Visit).filter(Visit.id == int(ref_str)).first()
# #     return None


# # def _save_artifact_b64(
# #     public_id: str, kind: str, data_uri: Optional[str]
# # ) -> Optional[str]:
# #     """Uploads base64 mask/overlay to Cloudinary. Falls back to local WebP if Cloudinary fails."""
# #     if not data_uri:
# #         return None

# #     # 1. Try Cloudinary first
# #     if upload_base64_image:
# #         url = upload_base64_image(data_uri, folder="dfu_artifacts")
# #         if url:
# #             return url

# #     # 2. Local Fallback
# #     try:
# #         _, b64_part = (
# #             data_uri.split(",", 1) if "," in data_uri else ("", data_uri)
# #         )
# #         raw = base64.b64decode(b64_part)
# #         arr = np.frombuffer(raw, dtype=np.uint8)
# #         img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
# #         if img is not None:
# #             ok, webp = cv2.imencode(
# #                 ".webp", img, [cv2.IMWRITE_WEBP_QUALITY, 85]
# #             )
# #             if ok:
# #                 path = os.path.join(ARTIFACT_DIR, f"{public_id}_{kind}.webp")
# #                 with open(path, "wb") as f:
# #                     f.write(webp.tobytes())
# #                 return f"path:{path}"
# #         path = os.path.join(ARTIFACT_DIR, f"{public_id}_{kind}.png")
# #         with open(path, "wb") as f:
# #             f.write(raw)
# #         return f"path:{path}"
# #     except Exception:
# #         return data_uri


# # def _load_artifact_b64(stored: Optional[str]) -> Optional[str]:
# #     """Returns Cloudinary URL directly or converts local file to data-URI."""
# #     if not stored:
# #         return None
# #     if stored.startswith("http://") or stored.startswith("https://"):
# #         return stored
# #     if stored.startswith("path:"):
# #         path = stored[5:]
# #         if not os.path.exists(path):
# #             return None
# #         ext = os.path.splitext(path)[1].lower().lstrip(".") or "png"
# #         mime = "image/webp" if ext == "webp" else "image/png"
# #         with open(path, "rb") as f:
# #             return f"data:{mime};base64," + base64.b64encode(f.read()).decode()
# #     return stored


# # def _save_upload(raw_bytes: bytes, ext: str = ".jpg") -> str:
# #     """Uploads original wound image to Cloudinary. Falls back to local disk."""
# #     if upload_base64_image:
# #         b64 = "data:image/jpeg;base64," + base64.b64encode(raw_bytes).decode()
# #         url = upload_base64_image(b64, folder="dfu_originals")
# #         if url:
# #             return url

# #     # Local fallback
# #     name = f"{uuid.uuid4().hex}{ext}"
# #     path = os.path.join(UPLOAD_DIR, name)
# #     with open(path, "wb") as f:
# #         f.write(raw_bytes)
# #     return path


# # def _authorize_visit_access(v: Visit, user: User, write: bool = False):
# #     if user.role == "patient":
# #         if not user.patient_profile or v.patient_id != user.patient_profile.id:
# #             raise HTTPException(403, "Not authorized to access this visit")
# #     elif user.role == "doctor":
# #         doc = user.doctor_profile
# #         if not doc or not doc.is_verified:
# #             raise HTTPException(403, "Not authorized to access this visit")
# #         is_assigned = v.patient.assigned_doctor_id == doc.id
# #         if write:
# #             if not is_assigned:
# #                 raise HTTPException(
# #                     403,
# #                     "Patient reassigned to another clinician — visit is"
# #                     " read-only",
# #                 )
# #         else:
# #             is_historical = v.doctor_id == doc.id or v.reviewed_by_id == user.id
# #             if not is_assigned and not is_historical:
# #                 raise HTTPException(403, "Not authorized to access this visit")
# #     else:
# #         raise HTTPException(403, "Not authorized")


# # def _load_image(raw_bytes) -> np.ndarray:
# #     return np.array(Image.open(io.BytesIO(raw_bytes)).convert("RGB"))


# # def _visit_to_dict(v: Visit, include_images=True):
# #     d = {
# #         "visit_id": v.id,
# #         "public_id": v.public_id,
# #         "created_at": _iso_utc(v.created_at),
# #         "phases_run": v.phases_run or "phase1",
# #         "patient_notes": v.patient_notes,
# #         "doctor_notes": v.doctor_notes,
# #         "review_status": v.review_status,
# #         "mask_confirmed": v.mask_confirmed,
# #         "image_quality": {
# #             "ok": v.image_quality_ok,
# #             "warnings": (
# #                 json.loads(v.image_quality_warnings)
# #                 if v.image_quality_warnings
# #                 else []
# #             ),
# #         },
# #     }

# #     if v.coverage_pct is not None:
# #         p1_feats = json.loads(v.features_json) if v.features_json else {}
# #         p1_wagner = None
# #         try:
# #             necrosis = p1_feats.get("Necrosis", 0)
# #             pus = p1_feats.get("Pus", 0)
# #             coverage = v.coverage_pct or 0
# #             infection_score = v.infection_score or 0

# #             if coverage == 0:
# #                 p1_wagner = {
# #                     "grade": 0,
# #                     "title": "Grade 0 — Pre-ulcer / At Risk",
# #                     "description": (
# #                         "No active ulcer detected. Preventive care"
# #                         " recommended."
# #                     ),
# #                     "color": "#2ecc71",
# #                     "confidence": 100.0,
# #                 }
# #             elif necrosis > 50 and coverage > 15:
# #                 p1_wagner = {
# #                     "grade": 5,
# #                     "title": "Grade 5 — Extensive Gangrene",
# #                     "description": (
# #                         "Critical: extensive necrosis. Possible major"
# #                         " amputation."
# #                     ),
# #                     "color": "#111111",
# #                     "confidence": 100.0,
# #                 }
# #             elif necrosis > 30:
# #                 p1_wagner = {
# #                     "grade": 4,
# #                     "title": "Grade 4 — Localized Gangrene",
# #                     "description": (
# #                         "Severe: localized necrosis. Surgical debridement"
# #                         " needed."
# #                     ),
# #                     "color": "#c0392b",
# #                     "confidence": 100.0,
# #                 }
# #             elif pus > 15 or infection_score > 65:
# #                 p1_wagner = {
# #                     "grade": 3,
# #                     "title": "Grade 3 — Deep Ulcer + Abscess",
# #                     "description": (
# #                         "Deep infection with abscess. Aggressive treatment"
# #                         " needed."
# #                     ),
# #                     "color": "#d35400",
# #                     "confidence": 100.0,
# #                 }
# #             elif coverage > 5 or infection_score > 40:
# #                 p1_wagner = {
# #                     "grade": 2,
# #                     "title": "Grade 2 — Deep Ulcer",
# #                     "description": (
# #                         "Ulcer extends to deeper tissues. Medical attention"
# #                         " needed."
# #                     ),
# #                     "color": "#e67e22",
# #                     "confidence": 100.0,
# #                 }
# #             elif coverage > 0:
# #                 p1_wagner = {
# #                     "grade": 1,
# #                     "title": "Grade 1 — Superficial Ulcer",
# #                     "description": "Superficial ulcer. Standard wound care.",
# #                     "color": "#f1c40f",
# #                     "confidence": 100.0,
# #                 }
# #             else:
# #                 p1_wagner = {
# #                     "grade": 0,
# #                     "title": "Grade 0 — Pre-ulcer",
# #                     "description": (
# #                         "No active ulcer. Maintain preventive care."
# #                     ),
# #                     "color": "#2ecc71",
# #                     "confidence": 100.0,
# #                 }
# #         except Exception:
# #             p1_wagner = None

# #         d["phase1"] = {
# #             "coverage_pct": v.coverage_pct,
# #             "severity_label": v.severity_label,
# #             "infection": {
# #                 "score": v.infection_score,
# #                 "level": v.infection_level,
# #                 "color": v.infection_color,
# #                 "override": v.infection_override,
# #                 "features": p1_feats,
# #             },
# #             "features": p1_feats,
# #             "wagner": p1_wagner,
# #         }
# #         if include_images and v.images:
# #             d["phase1"]["images"] = {
# #                 "overlay": _load_artifact_b64(v.images.overlay_b64),
# #                 "boundary": _load_artifact_b64(v.images.boundary_b64),
# #                 "mask": _load_artifact_b64(v.images.mask_b64),
# #             }

# #     if getattr(v, "p2_coverage_pct", None) is not None:
# #         p2_feats = json.loads(v.p2_features_json) if v.p2_features_json else {}
# #         d["phase2"] = {
# #             "coverage_pct": v.p2_coverage_pct,
# #             "severity_label": v.p2_severity_label,
# #             "infection": {
# #                 "score": v.p2_infection_score,
# #                 "level": v.p2_infection_level,
# #                 "color": v.p2_infection_color,
# #                 "override": v.p2_infection_override,
# #                 "features": p2_feats,
# #             },
# #             "features": p2_feats,
# #             "wagner": {
# #                 "grade": v.p2_wagner_grade,
# #                 "confidence": v.p2_wagner_confidence,
# #                 "title": v.p2_wagner_title,
# #                 "description": v.p2_wagner_description,
# #                 "color": v.p2_wagner_color,
# #             },
# #         }
# #         if include_images and v.images:
# #             d["phase2"]["images"] = {
# #                 "overlay": _load_artifact_b64(v.images.p2_overlay_b64),
# #                 "boundary": _load_artifact_b64(v.images.p2_boundary_b64),
# #                 "mask": _load_artifact_b64(v.images.p2_mask_b64),
# #                 "tissue": _load_artifact_b64(v.images.p2_tissue_b64),
# #             }
# #     return d


# # # =====================================================================
# # # UPLOAD
# # # =====================================================================
# # @router.post("/upload")
# # async def upload_visit(
# #     background_tasks: BackgroundTasks,
# #     file: UploadFile = File(...),
# #     notes: str = Form(""),
# #     phases: str = Form("phase1"),
# #     user: User = Depends(require_role("patient")),
# #     db: Session = Depends(get_db),
# # ):
# #     if not user.patient_profile:
# #         raise HTTPException(400, "Patient profile missing")
# #     raw = await file.read()
# #     if len(raw) > MAX_UPLOAD_BYTES:
# #         raise HTTPException(400, "Image file too large (max 15 MB)")
# #     try:
# #         image = _load_image(raw)
# #     except Exception:
# #         raise HTTPException(400, "Could not read image")

# #     wanted = {
# #         p.strip()
# #         for p in phases.split(",")
# #         if p.strip() in ("phase1", "phase2")
# #     } or {"phase1"}
# #     p1_res = p2_res = None
# #     errors = []

# #     if "phase1" in wanted:
# #         try:
# #             p1_res = await run_in_threadpool(phase1.analyze, image)
# #         except Exception as e:
# #             errors.append(f"Phase 1 failed: {e}")
# #     if "phase2" in wanted:
# #         try:
# #             p2_res = await run_in_threadpool(phase2.analyze, image)
# #         except Exception as e:
# #             errors.append(f"Phase 2 failed: {e}")

# #     if not p1_res and not p2_res:
# #         raise HTTPException(500, "; ".join(errors) or "Analysis failed")

# #     uploaded_url = _save_upload(raw)

# #     visit = Visit(
# #         public_id=uuid.uuid4().hex[:8],
# #         patient_id=user.patient_profile.id,
# #         doctor_id=user.patient_profile.assigned_doctor_id,
# #         image_path=uploaded_url,
# #         patient_notes=notes,
# #         phases_run=",".join(sorted(wanted)),
# #     )

# #     if p1_res:
# #         visit.coverage_pct = p1_res["coverage_pct"]
# #         visit.severity_label = p1_res["severity_label"]
# #         visit.infection_score = p1_res["infection"]["score"]
# #         visit.infection_level = p1_res["infection"]["level"]
# #         visit.infection_color = p1_res["infection"]["color"]
# #         visit.infection_override = p1_res["infection"].get("override")
# #         visit.features_json = json.dumps(p1_res["features"])
# #         visit.image_quality_ok = p1_res["image_quality"]["ok"]
# #         visit.image_quality_warnings = json.dumps(
# #             p1_res["image_quality"]["warnings"]
# #         )
# #     if p2_res:
# #         visit.p2_coverage_pct = p2_res["coverage_pct"]
# #         visit.p2_severity_label = p2_res["severity_label"]
# #         visit.p2_infection_score = p2_res["infection"]["score"]
# #         visit.p2_infection_level = p2_res["infection"]["level"]
# #         visit.p2_infection_color = p2_res["infection"]["color"]
# #         visit.p2_infection_override = p2_res["infection"].get("override")
# #         visit.p2_features_json = json.dumps(p2_res["features"])
# #         w = p2_res["wagner"]
# #         visit.p2_wagner_grade = w["grade"]
# #         visit.p2_wagner_confidence = w["confidence"]
# #         visit.p2_wagner_title = w["title"]
# #         visit.p2_wagner_description = w["description"]
# #         visit.p2_wagner_color = w["color"]
# #         if not p1_res:
# #             q_ok, q_warn = phase1.check_image_quality(image)
# #             visit.image_quality_ok = q_ok
# #             visit.image_quality_warnings = json.dumps(q_warn)

# #     db.add(visit)
# #     db.commit()
# #     db.refresh(visit)

# #     imgs = VisitImage(visit_id=visit.id)
# #     if p1_res:
# #         imgs.overlay_b64 = _save_artifact_b64(
# #             visit.public_id, "p1_overlay", p1_res["images"]["overlay"]
# #         )
# #         imgs.boundary_b64 = _save_artifact_b64(
# #             visit.public_id, "p1_boundary", p1_res["images"]["boundary"]
# #         )
# #         imgs.mask_b64 = _save_artifact_b64(
# #             visit.public_id, "p1_mask", p1_res["images"]["mask"]
# #         )
# #     if p2_res:
# #         imgs.p2_overlay_b64 = _save_artifact_b64(
# #             visit.public_id, "p2_overlay", p2_res["images"]["overlay"]
# #         )
# #         imgs.p2_boundary_b64 = _save_artifact_b64(
# #             visit.public_id, "p2_boundary", p2_res["images"]["boundary"]
# #         )
# #         imgs.p2_mask_b64 = _save_artifact_b64(
# #             visit.public_id, "p2_mask", p2_res["images"]["mask"]
# #         )
# #         imgs.p2_tissue_b64 = _save_artifact_b64(
# #             visit.public_id, "p2_tissue", p2_res["images"]["tissue"]
# #         )

# #     db.add(imgs)
# #     db.commit()
# #     db.refresh(visit)

# #     # Email notification to assigned doctor
# #     if visit.doctor_id:
# #         doc = db.query(Doctor).filter(Doctor.id == visit.doctor_id).first()
# #         if doc and doc.user and doc.user.email:
# #             sev = (
# #                 visit.p2_severity_label
# #                 or visit.severity_label
# #                 or "Ready for review"
# #             )
# #             cov = (
# #                 visit.p2_coverage_pct
# #                 if visit.p2_coverage_pct is not None
# #                 else visit.coverage_pct
# #             )
# #             details = [
# #                 ("Patient", user.full_name),
# #                 ("Scan ID", f"#{visit.public_id}"),
# #                 ("AI Severity", str(sev)),
# #             ]
# #             if cov is not None:
# #                 details.append(("Wound Coverage", f"{cov:.2f}%"))
# #             plain, html_body = build_platform_email(
# #                 title="New Patient Wound Scan Uploaded",
# #                 greeting=f"Hello Dr. {doc.user.full_name},",
# #                 intro=(
# #                     f"Your patient {user.full_name} uploaded a new diabetic"
# #                     " foot ulcer photograph for clinical evaluation."
# #                 ),
# #                 details=details,
# #                 quote_label="Patient Notes" if notes else None,
# #                 quote_text=notes or None,
# #                 action_note=(
# #                     "Next step: Open your Clinician Portal -> Queue and review"
# #                     f" Case #{visit.public_id}."
# #                 ),
# #             )
# #             background_tasks.add_task(
# #                 send_email,
# #                 doc.user.email,
# #                 f"New Wound Scan (#{visit.public_id}) from {user.full_name} -"
# #                 " DFU Analyser",
# #                 plain,
# #                 html_body,
# #             )

# #     out = _visit_to_dict(visit)
# #     if errors:
# #         out["partial_errors"] = errors
# #     return out


# # # =====================================================================
# # # HISTORY & FETCH
# # # =====================================================================
# # @router.get("/history")
# # def my_history(
# #     limit: int = 50,
# #     offset: int = 0,
# #     user: User = Depends(require_role("patient")),
# #     db: Session = Depends(get_db),
# # ):
# #     if not user.patient_profile:
# #         return []
# #     limit = max(1, min(limit, 100))
# #     rows = (
# #         db.query(Visit)
# #         .filter(Visit.patient_id == user.patient_profile.id)
# #         .order_by(Visit.created_at.desc())
# #         .offset(max(0, offset))
# #         .limit(limit)
# #         .all()
# #     )
# #     return [
# #         {
# #             "visit_id": v.id,
# #             "public_id": v.public_id,
# #             "created_at": _iso_utc(v.created_at),
# #             "phases_run": v.phases_run or "phase1",
# #             "coverage_pct": (
# #                 v.coverage_pct
# #                 if v.coverage_pct is not None
# #                 else v.p2_coverage_pct
# #             ),
# #             "severity_label": v.severity_label or v.p2_severity_label,
# #             "review_status": v.review_status,
# #         }
# #         for v in rows
# #     ]


# # @router.get("/doctor/patients")
# # def doctor_assigned_patients(
# #     limit: int = 100,
# #     offset: int = 0,
# #     user: User = Depends(require_role("doctor")),
# #     db: Session = Depends(get_db),
# # ):
# #     if not user.doctor_profile:
# #         return []
# #     doc = user.doctor_profile
# #     limit = max(1, min(limit, 200))

# #     hist_visit_pids = {
# #         r[0]
# #         for r in db.query(Visit.patient_id)
# #         .filter(or_(Visit.doctor_id == doc.id, Visit.reviewed_by_id == user.id))
# #         .distinct()
# #         .all()
# #     }
# #     msg_uids = set()
# #     for s_id, r_id in db.query(Message.sender_id, Message.receiver_id).filter(
# #         or_(Message.sender_id == user.id, Message.receiver_id == user.id)
# #     ).all():
# #         msg_uids.add(r_id if s_id == user.id else s_id)

# #     pts = (
# #         db.query(Patient)
# #         .filter(
# #             or_(
# #                 Patient.assigned_doctor_id == doc.id,
# #                 Patient.id.in_(hist_visit_pids) if hist_visit_pids else False,
# #                 Patient.user_id.in_(msg_uids) if msg_uids else False,
# #             )
# #         )
# #         .all()
# #     )

# #     items = []
# #     for p in pts:
# #         is_active = p.assigned_doctor_id == doc.id
# #         vis_visits = (
# #             list(p.visits)
# #             if is_active
# #             else [
# #                 v
# #                 for v in p.visits
# #                 if (v.doctor_id == doc.id or v.reviewed_by_id == user.id)
# #             ]
# #         )
# #         vis_visits.sort(key=lambda v: v.created_at, reverse=True)
# #         latest_v = vis_visits[0] if vis_visits else None
# #         latest_v_dt = latest_v.created_at if latest_v else None
# #         assign_dt = p.assigned_at or p.user.created_at
# #         activity_candidates = [
# #             d
# #             for d in (
# #                 latest_v_dt,
# #                 assign_dt if is_active else None,
# #                 p.user.created_at,
# #             )
# #             if d is not None
# #         ]
# #         anchor_dt = (
# #             max(activity_candidates)
# #             if activity_candidates
# #             else datetime.utcnow()
# #         )
# #         pending_cnt = sum(1 for v in vis_visits if v.review_status == "pending")
# #         items.append(
# #             (
# #                 anchor_dt,
# #                 {
# #                     "patient_id": p.public_id or str(p.id),
# #                     "patient_user_id": p.user_id,
# #                     "patient_name": p.user.full_name,
# #                     "email": p.user.email,
# #                     "visit_count": len(vis_visits),
# #                     "pending_count": pending_cnt,
# #                     "is_active_assignment": is_active,
# #                     "assigned_at": _iso_utc(assign_dt),
# #                     "latest_visit_at": _iso_utc(latest_v_dt),
# #                     "latest_activity_at": _iso_utc(anchor_dt),
# #                     "latest_visit": (
# #                         {
# #                             "visit_id": latest_v.id,
# #                             "public_id": latest_v.public_id,
# #                             "created_at": _iso_utc(latest_v.created_at),
# #                             "coverage_pct": (
# #                                 latest_v.coverage_pct
# #                                 if latest_v.coverage_pct is not None
# #                                 else latest_v.p2_coverage_pct
# #                             ),
# #                             "severity_label": (
# #                                 latest_v.severity_label
# #                                 or latest_v.p2_severity_label
# #                             ),
# #                             "review_status": latest_v.review_status,
# #                         }
# #                         if latest_v
# #                         else None
# #                     ),
# #                 },
# #             )
# #         )

# #     items.sort(key=lambda pair: pair[0], reverse=True)
# #     off = max(0, offset)
# #     return [row for _, row in items[off : off + limit]]


# # @router.get("/doctor/unassigned-patients")
# # def doctor_unassigned_patients(
# #     user: User = Depends(require_role("doctor")), db: Session = Depends(get_db)
# # ):
# #     doc = user.doctor_profile
# #     if not doc or not doc.is_verified:
# #         raise HTTPException(403, "Verified doctor account required")
# #     pts = (
# #         db.query(Patient)
# #         .filter(Patient.assigned_doctor_id.is_(None))
# #         .order_by(Patient.id.desc())
# #         .all()
# #     )
# #     return [
# #         {
# #             "patient_id": p.public_id or str(p.id),
# #             "patient_user_id": p.user_id,
# #             "patient_name": p.user.full_name,
# #             "email": p.user.email,
# #             "created_at": _iso_utc(p.user.created_at),
# #             "visit_count": len(p.visits),
# #         }
# #         for p in pts
# #     ]


# # @router.post("/doctor/claim-patient/{patient_ref}")
# # def doctor_claim_patient(
# #     patient_ref: str,
# #     user: User = Depends(require_role("doctor")),
# #     db: Session = Depends(get_db),
# # ):
# #     doc = user.doctor_profile
# #     if not doc or not doc.is_verified:
# #         raise HTTPException(403, "Verified doctor account required")
# #     p = _find_patient(db, patient_ref)
# #     if not p:
# #         raise HTTPException(404, "Patient not found")
# #     if p.assigned_doctor_id is not None and p.assigned_doctor_id != doc.id:
# #         raise HTTPException(
# #             400, "Patient is already assigned to another clinician"
# #         )
# #     p.assigned_doctor_id = doc.id
# #     p.assigned_at = datetime.utcnow()
# #     db.commit()
# #     return {"status": "assigned", "patient_id": p.public_id or str(p.id)}


# # @router.get("/doctor/my-patients")
# # def doctor_patient_visits(
# #     limit: int = 100,
# #     offset: int = 0,
# #     user: User = Depends(require_role("doctor")),
# #     db: Session = Depends(get_db),
# # ):
# #     if not user.doctor_profile:
# #         return []
# #     doc = user.doctor_profile
# #     limit = max(1, min(limit, 200))
# #     rows = (
# #         db.query(Visit)
# #         .join(Patient, Visit.patient_id == Patient.id)
# #         .filter(
# #             or_(
# #                 Patient.assigned_doctor_id == doc.id,
# #                 Visit.doctor_id == doc.id,
# #                 Visit.reviewed_by_id == user.id,
# #             )
# #         )
# #         .order_by(Visit.created_at.desc())
# #         .offset(max(0, offset))
# #         .limit(limit)
# #         .all()
# #     )
# #     return [
# #         {
# #             "visit_id": v.id,
# #             "public_id": v.public_id,
# #             "created_at": _iso_utc(v.created_at),
# #             "phases_run": v.phases_run or "phase1",
# #             "coverage_pct": (
# #                 v.coverage_pct
# #                 if v.coverage_pct is not None
# #                 else v.p2_coverage_pct
# #             ),
# #             "severity_label": v.severity_label or v.p2_severity_label,
# #             "wagner_grade": v.p2_wagner_grade,
# #             "review_status": v.review_status,
# #             "patient_name": v.patient.user.full_name,
# #             "patient_id": v.patient.public_id or str(v.patient_id),
# #             "patient_user_id": v.patient.user_id,
# #             "is_current_patient": (v.patient.assigned_doctor_id == doc.id),
# #         }
# #         for v in rows
# #     ]


# # @router.get("/{visit_ref}")
# # def get_visit(
# #     visit_ref: str,
# #     user: User = Depends(get_current_user),
# #     db: Session = Depends(get_db),
# # ):
# #     v = _find_visit(db, visit_ref)
# #     if not v:
# #         raise HTTPException(404, "Visit not found")
# #     _authorize_visit_access(v, user, write=False)
# #     out = _visit_to_dict(v)
# #     out["patient_id"] = v.patient.public_id or str(v.patient_id)
# #     out["patient_user_id"] = v.patient.user.id
# #     out["can_edit"] = bool(
# #         user.role == "doctor"
# #         and user.doctor_profile
# #         and v.patient.assigned_doctor_id == user.doctor_profile.id
# #     )
# #     return out


# # @router.get("/{visit_ref}/image")
# # def get_visit_image(
# #     visit_ref: str,
# #     user: User = Depends(get_current_user),
# #     db: Session = Depends(get_db),
# # ):
# #     v = _find_visit(db, visit_ref)
# #     if not v:
# #         raise HTTPException(404, "Visit not found")
# #     _authorize_visit_access(v, user, write=False)
# #     if not v.image_path:
# #         raise HTTPException(404, "Original image not found")

# #     if v.image_path.startswith("http://") or v.image_path.startswith(
# #         "https://"
# #     ):
# #         return RedirectResponse(url=v.image_path)
# #     if not os.path.exists(v.image_path):
# #         raise HTTPException(404, "Original image not found on server")
# #     return FileResponse(v.image_path)


# # # =====================================================================
# # # DOCTOR REVIEW
# # # =====================================================================
# # class ReviewIn(BaseModel):
# #     doctor_notes: str = ""
# #     mask_confirmed: Optional[bool] = None
# #     review_status: str = "reviewed"


# # @router.post("/{visit_ref}/review")
# # def review_visit(
# #     visit_ref: str,
# #     body: ReviewIn,
# #     background_tasks: BackgroundTasks,
# #     user: User = Depends(require_role("doctor")),
# #     db: Session = Depends(get_db),
# # ):
# #     v = _find_visit(db, visit_ref)
# #     if not v:
# #         raise HTTPException(404, "Visit not found")
# #     _authorize_visit_access(v, user, write=True)
# #     v.doctor_notes = body.doctor_notes
# #     v.mask_confirmed = body.mask_confirmed
# #     v.review_status = body.review_status
# #     v.reviewed_by_id = user.id
# #     v.reviewed_at = datetime.utcnow()
# #     db.commit()
# #     db.refresh(v)

# #     # Email notification to patient upon review
# #     if v.patient and v.patient.user and v.patient.user.email:
# #         mask_label = (
# #             "Approved / Confirmed"
# #             if body.mask_confirmed is True
# #             else (
# #                 "Flagged for re-check"
# #                 if body.mask_confirmed is False
# #                 else "Not specified"
# #             )
# #         )
# #         plain, html_body = build_platform_email(
# #             title="Your Wound Scan Review is Ready",
# #             greeting=f"Hello {v.patient.user.full_name},",
# #             intro=(
# #                 f"Dr. {user.full_name} completed a clinical review of your"
# #                 f" wound scan (#{v.public_id})."
# #             ),
# #             details=[
# #                 ("Reviewing Clinician", f"Dr. {user.full_name}"),
# #                 ("Scan ID", f"#{v.public_id}"),
# #                 ("Review Status", str(body.review_status)),
# #                 ("Wound Mask Status", mask_label),
# #             ],
# #             quote_label="Clinician Notes" if body.doctor_notes else None,
# #             quote_text=body.doctor_notes or None,
# #             action_note=(
# #                 "Next step: Sign in to your Patient Portal -> History to"
# #                 " inspect the updated review, mask confirmation, and notes (or"
# #                 " message your doctor with questions)."
# #             ),
# #             accent="#30d158" if body.mask_confirmed is True else "#14b8a6",
# #         )
# #         background_tasks.add_task(
# #             send_email,
# #             v.patient.user.email,
# #             f"Scan #{v.public_id} Reviewed by Dr. {user.full_name} - DFU"
# #             " Analyser",
# #             plain,
# #             html_body,
# #         )

# #     return get_visit(v.public_id, user, db)


# # # =====================================================================
# # # PHASE 1 SIMULATION
# # # =====================================================================
# # @router.post("/{visit_ref}/simulate")
# # def simulate_progression(
# #     visit_ref: str,
# #     user: User = Depends(get_current_user),
# #     db: Session = Depends(get_db),
# # ):
# #     v = _find_visit(db, visit_ref)
# #     if not v:
# #         raise HTTPException(404, "Visit not found")
# #     _authorize_visit_access(v, user)

# #     try:
# #         if v.image_path.startswith("http://") or v.image_path.startswith(
# #             "https://"
# #         ):
# #             req = urllib.request.Request(
# #                 v.image_path, headers={"User-Agent": "Mozilla/5.0"}
# #             )
# #             raw = urllib.request.urlopen(req).read()
# #             image = np.array(Image.open(io.BytesIO(raw)).convert("RGB"))
# #         elif os.path.exists(v.image_path):
# #             image = np.array(Image.open(v.image_path).convert("RGB"))
# #         else:
# #             raise HTTPException(404, "Image file missing on server")

# #         return phase1.simulate_progression(image)
# #     except HTTPException:
# #         raise
# #     except Exception as e:
# #         raise HTTPException(500, f"Simulation failed: {e}")


# # # =====================================================================
# # # TWO-VISIT COMPARISON
# # # =====================================================================
# # class CompareIn(BaseModel):
# #     old_visit_id: Union[int, str]
# #     new_visit_id: Union[int, str]
# #     phase: str = "phase1"


# # @router.post("/compare")
# # def compare_visits(
# #     body: CompareIn,
# #     user: User = Depends(get_current_user),
# #     db: Session = Depends(get_db),
# # ):
# #     old = _find_visit(db, body.old_visit_id)
# #     new = _find_visit(db, body.new_visit_id)
# #     if not old or not new:
# #         raise HTTPException(404, "One or both visits not found")
# #     _authorize_visit_access(old, user)
# #     _authorize_visit_access(new, user)
# #     if old.patient_id != new.patient_id:
# #         raise HTTPException(400, "Visits must belong to the same patient")

# #     old_d = _visit_to_dict(old)
# #     new_d = _visit_to_dict(new)

# #     if body.phase not in old_d or body.phase not in new_d:
# #         raise HTTPException(
# #             400, f"Missing {body.phase} data in one of the visits"
# #         )

# #     if body.phase == "phase2":
# #         result = phase2.compare_visits(old_d["phase2"], new_d["phase2"])
# #         return {
# #             "phase": "phase2",
# #             "old_visit": {
# #                 "id": old.id,
# #                 "public_id": old.public_id,
# #                 "date": _iso_utc(old.created_at),
# #                 "data": old_d["phase2"],
# #             },
# #             "new_visit": {
# #                 "id": new.id,
# #                 "public_id": new.public_id,
# #                 "date": _iso_utc(new.created_at),
# #                 "data": new_d["phase2"],
# #             },
# #             "deltas": result["deltas"],
# #             "verdict": result["verdict"],
# #         }

# #     op = old_d["phase1"]
# #     np_res = new_d["phase1"]
# #     deltas = {
# #         "coverage_pct": {
# #             "old": op["coverage_pct"],
# #             "new": np_res["coverage_pct"],
# #             "delta": round(np_res["coverage_pct"] - op["coverage_pct"], 3),
# #         },
# #         "infection_score": {
# #             "old": op["infection"]["score"],
# #             "new": np_res["infection"]["score"],
# #             "delta": round(
# #                 np_res["infection"]["score"] - op["infection"]["score"], 2
# #             ),
# #         },
# #         "features": {},
# #     }
# #     for k in set(op["features"]) | set(np_res["features"]):
# #         ov = float(op["features"].get(k, 0) or 0)
# #         nv = float(np_res["features"].get(k, 0) or 0)
# #         deltas["features"][k] = {
# #             "old": ov,
# #             "new": nv,
# #             "delta": round(nv - ov, 2),
# #         }

# #     status = "DETERIORATING" if deltas["infection_score"]["delta"] > 15 else "STABLE"
# #     return {
# #         "phase": "phase1",
# #         "old_visit": {
# #             "id": old.id,
# #             "public_id": old.public_id,
# #             "date": _iso_utc(old.created_at),
# #             "data": op,
# #         },
# #         "new_visit": {
# #             "id": new.id,
# #             "public_id": new.public_id,
# #             "date": _iso_utc(new.created_at),
# #             "data": np_res,
# #         },
# #         "deltas": deltas,
# #         "verdict": {
# #             "status": status,
# #             "color": "#c0392b" if status == "DETERIORATING" else "#3498db",
# #             "action": (
# #                 "Urgent review needed."
# #                 if status == "DETERIORATING"
# #                 else "Continue current care."
# #             ),
# #             "detail": "Phase 1 rule-based comparison.",
# #         },
# #     }