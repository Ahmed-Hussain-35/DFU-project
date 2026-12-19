import io
import os
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

# Isolate DB and uploads in a temp directory before importing app
_TMP_DIR = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(_TMP_DIR.name, 'test.db')}"
os.environ["UPLOAD_DIR"] = os.path.join(_TMP_DIR.name, "uploads")
os.environ["ARTIFACT_DIR"] = os.path.join(_TMP_DIR.name, "artifacts")
os.environ["LICENSE_DIR"] = os.path.join(_TMP_DIR.name, "licenses")
os.environ["ADMIN_KEY"] = "test-admin-key"
os.environ["ADMIN_INVITE_KEY"] = "test-admin-invite-key"
os.environ["DISABLE_RATE_LIMIT"] = "1"

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app.models import init_db, SessionLocal, User, engine  # noqa: E402


def _make_png_bytes():
    buf = io.BytesIO()
    Image.new("RGB", (256, 256), color=(180, 120, 120)).save(buf, format="PNG")
    return buf.getvalue()


class TestDFUPlatform(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        engine.dispose()

    def _register_doctor(self, email, name="Dr. House"):
        r = self.client.post("/auth/register", json={
            "email": email,
            "password": "password123",
            "full_name": name,
            "role": "doctor",
            "license_number": "LIC-999",
            "medical_council": "State Council",
        })
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def _register_patient(self, email, doctor_id, name="Jane Doe"):
        return self.client.post("/auth/register", json={
            "email": email,
            "password": "password123",
            "full_name": name,
            "role": "patient",
            "doctor_id": doctor_id,
        })

    def test_01_register_validation_and_no_orphan_user(self):
        # Registering with invalid/unverified doctor_id must fail and not leave an orphan User
        r = self._register_patient("orphan@example.com", doctor_id=99999)
        self.assertEqual(r.status_code, 400)
        with SessionLocal() as db:
            self.assertIsNone(db.query(User).filter(User.email == "orphan@example.com").first())

        # Unverified doctor cannot be selected by patient
        doc = self._register_doctor("unverified@example.com", "Unverified Doc")
        pending = self.client.get("/admin/pending-doctors", headers={"X-Admin-Key": "test-admin-key"}).json()
        doc_id = next(d["doctor_id"] for d in pending if d["email"] == "unverified@example.com")

        r2 = self._register_patient("pat_unv@example.com", doctor_id=doc_id)
        self.assertEqual(r2.status_code, 400)
        self.assertIn("not verified", r2.json()["detail"].lower())

        # Approve doctor and verify /auth/me reflects it
        app_res = self.client.post(f"/admin/approve-doctor/{doc_id}", headers={"X-Admin-Key": "test-admin-key"})
        self.assertEqual(app_res.status_code, 200)
        me = self.client.get("/auth/me", headers={"Authorization": f"Bearer {doc['access_token']}"}).json()
        self.assertTrue(me["is_verified"])

    def test_02_new_patient_visible_and_chat_works_with_zero_visits(self):
        doc = self._register_doctor("doc_chat@example.com", "Dr. Chat")
        pending = self.client.get("/admin/pending-doctors", headers={"X-Admin-Key": "test-admin-key"}).json()
        doc_id = next(d["doctor_id"] for d in pending if d["email"] == "doc_chat@example.com")
        self.client.post(f"/admin/approve-doctor/{doc_id}", headers={"X-Admin-Key": "test-admin-key"})

        pat_res = self._register_patient("newpat@example.com", doctor_id=doc_id, name="New Patient")
        self.assertEqual(pat_res.status_code, 200, pat_res.text)
        pat = pat_res.json()

        # Doctor should immediately see the new patient even with 0 visits, with PT- public_id
        pts = self.client.get("/visits/doctor/patients", headers={"Authorization": f"Bearer {doc['access_token']}"})
        self.assertEqual(pts.status_code, 200)
        pt_list = pts.json()
        self.assertEqual(len(pt_list), 1)
        self.assertTrue(str(pt_list[0]["patient_id"]).startswith("PT-"))
        self.assertEqual(pt_list[0]["patient_name"], "New Patient")
        self.assertEqual(pt_list[0]["patient_user_id"], pat["user_id"])
        self.assertEqual(pt_list[0]["visit_count"], 0)

        # Doctor can immediately chat via WebSocket with the new patient
        with self.client.websocket_connect(f"/ws/chat?token={doc['access_token']}") as ws_doc:
            with self.client.websocket_connect(f"/ws/chat?token={pat['access_token']}") as ws_pat:
                ws_doc.send_json({"to_user_id": pt_list[0]["patient_user_id"], "content": "Hello New Patient!"})
                msg_pat = ws_pat.receive_json()
                self.assertEqual(msg_pat["content"], "Hello New Patient!")
                self.assertEqual(msg_pat["sender_id"], doc["user_id"])

    def test_03_visit_upload_idor_and_review(self):
        doc1 = self._register_doctor("doc1@example.com", "Dr. One")
        doc2 = self._register_doctor("doc2@example.com", "Dr. Two")
        pending = self.client.get("/admin/pending-doctors", headers={"X-Admin-Key": "test-admin-key"}).json()
        d1_id = next(d["doctor_id"] for d in pending if d["email"] == "doc1@example.com")
        d2_id = next(d["doctor_id"] for d in pending if d["email"] == "doc2@example.com")
        self.client.post(f"/admin/approve-doctor/{d1_id}", headers={"X-Admin-Key": "test-admin-key"})
        self.client.post(f"/admin/approve-doctor/{d2_id}", headers={"X-Admin-Key": "test-admin-key"})

        pat1 = self._register_patient("pat1@example.com", doctor_id=d1_id, name="Pat One").json()
        pat2 = self._register_patient("pat2@example.com", doctor_id=d2_id, name="Pat Two").json()

        fake_p1 = {
            "coverage_pct": 2.5,
            "severity_label": "MODERATE",
            "infection": {"score": 35.0, "level": "MILD INFECTION", "color": "#f39c12", "override": None},
            "wagner": {"grade": 1, "title": "Grade 1", "description": "Superficial", "color": "#f1c40f"},
            "features": {"Redness": 20.0, "Necrosis": 0.0, "Pus": 0.0, "Swelling": 10.0, "Irregularity": 15.0, "Size": 30},
            "image_quality": {"ok": False, "warnings": ["Image appears blurry (sharpness 20)"]},
            "images": {"overlay": "data:image/png;base64,AA==", "boundary": "data:image/png;base64,AA==", "mask": "data:image/png;base64,AA=="},
        }

        with patch("app.routers.visits_router.phase1.analyze", return_value=fake_p1):
            up = self.client.post(
                "/visits/upload",
                headers={"Authorization": f"Bearer {pat1['access_token']}"},
                files={"file": ("wound.png", _make_png_bytes(), "image/png")},
                data={"notes": "Sore edge", "phases": "phase1"},
            )
        self.assertEqual(up.status_code, 200, up.text)
        visit_id = up.json()["visit_id"]
        self.assertFalse(up.json()["image_quality"]["ok"])

        # Original image endpoint works for owner and assigned doctor
        img_pat = self.client.get(f"/visits/{visit_id}/image", headers={"Authorization": f"Bearer {pat1['access_token']}"})
        self.assertEqual(img_pat.status_code, 200)
        img_doc1 = self.client.get(f"/visits/{visit_id}/image", headers={"Authorization": f"Bearer {doc1['access_token']}"})
        self.assertEqual(img_doc1.status_code, 200)

        # IDOR: pat2 and doc2 must get 403
        self.assertEqual(self.client.get(f"/visits/{visit_id}", headers={"Authorization": f"Bearer {pat2['access_token']}"}).status_code, 403)
        self.assertEqual(self.client.get(f"/visits/{visit_id}/image", headers={"Authorization": f"Bearer {pat2['access_token']}"}).status_code, 403)
        self.assertEqual(self.client.get(f"/visits/{visit_id}", headers={"Authorization": f"Bearer {doc2['access_token']}"}).status_code, 403)
        self.assertEqual(self.client.post(f"/visits/{visit_id}/review", headers={"Authorization": f"Bearer {doc2['access_token']}"}, json={"doctor_notes": "hack"}).status_code, 403)

        # Missing visit review returns 404 (not 500)
        self.assertEqual(self.client.post("/visits/99999/review", headers={"Authorization": f"Bearer {doc1['access_token']}"}, json={"doctor_notes": "x"}).status_code, 404)

        # Assigned doctor can review using public_id token
        public_id = up.json()["public_id"]
        self.assertTrue(len(public_id) == 8)
        by_token = self.client.get(f"/visits/{public_id}", headers={"Authorization": f"Bearer {doc1['access_token']}"})
        self.assertEqual(by_token.status_code, 200)
        self.assertEqual(by_token.json()["visit_id"], visit_id)

        rev = self.client.post(
            f"/visits/{public_id}/review",
            headers={"Authorization": f"Bearer {doc1['access_token']}"},
            json={"doctor_notes": "Keep clean", "mask_confirmed": True, "review_status": "reviewed"},
        )
        self.assertEqual(rev.status_code, 200)
        self.assertEqual(rev.json()["review_status"], "reviewed")
        self.assertEqual(rev.json()["doctor_notes"], "Keep clean")

    def test_04_google_oauth_and_health_headers(self):
        # Health endpoint and security headers
        h = self.client.get("/health")
        self.assertEqual(h.status_code, 200)
        self.assertEqual(h.json(), {"status": "ok"})
        self.assertEqual(h.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(h.headers.get("X-Frame-Options"), "DENY")

        # Hosted legal pages for Google OAuth Branding verification
        self.assertEqual(self.client.get("/privacy.html").status_code, 200)
        self.assertEqual(self.client.get("/terms.html").status_code, 200)

        # Create a verified doctor for onboarding
        self._register_doctor("gdoc@example.com", "Dr. Google")
        pending = self.client.get("/admin/pending-doctors", headers={"X-Admin-Key": "test-admin-key"}).json()
        gdoc_id = next(d["doctor_id"] for d in pending if d["email"] == "gdoc@example.com")
        self.client.post(f"/admin/approve-doctor/{gdoc_id}", headers={"X-Admin-Key": "test-admin-key"})

        fake_google_info = {"email": "gpatient@gmail.com", "email_verified": True, "name": "Google Patient"}
        with patch("app.routers.auth_router._verify_google_token", return_value=fake_google_info):
            # Step 1: New Google user -> needs_onboarding
            r1 = self.client.post("/auth/google", json={"id_token": "fake-id-token"})
            self.assertEqual(r1.status_code, 200)
            self.assertTrue(r1.json().get("needs_onboarding"))

            # Step 2: Complete onboarding as patient
            r2 = self.client.post("/auth/google", json={"id_token": "fake-id-token", "role": "patient", "doctor_id": gdoc_id})
            self.assertEqual(r2.status_code, 200, r2.text)
            self.assertIn("access_token", r2.json())

            # Step 3: Subsequent Google sign-in logs directly in
            r3 = self.client.post("/auth/google", json={"id_token": "fake-id-token"})
            self.assertEqual(r3.status_code, 200)
            self.assertEqual(r3.json()["role"], "patient")
            self.assertIn("access_token", r3.json())

    def test_05_patient_signup_without_doctor_then_assign_after_login(self):
        # Patient registers with doctor_id=None
        r = self.client.post("/auth/register", json={
            "email": "nodoctor@example.com",
            "password": "password123",
            "full_name": "Solo Patient",
            "role": "patient",
            "doctor_id": None,
        })
        self.assertEqual(r.status_code, 200, r.text)
        tok = r.json()["access_token"]

        # /messages/patient/contact returns assigned=False (200)
        c1 = self.client.get("/messages/patient/contact", headers={"Authorization": f"Bearer {tok}"})
        self.assertEqual(c1.status_code, 200)
        self.assertFalse(c1.json()["assigned"])

        # Create & approve a doctor, then patient selects doctor after login
        self._register_doctor("picklater@example.com", "Dr. PickLater")
        pending = self.client.get("/admin/pending-doctors", headers={"X-Admin-Key": "test-admin-key"}).json()
        doc_id = next(d["doctor_id"] for d in pending if d["email"] == "picklater@example.com")
        self.assertTrue(str(doc_id).startswith("DR-"))
        self.client.post(f"/admin/approve-doctor/{doc_id}", headers={"X-Admin-Key": "test-admin-key"})

        chg = self.client.post("/auth/patient/change-doctor", headers={"Authorization": f"Bearer {tok}"}, json={"doctor_id": doc_id})
        self.assertEqual(chg.status_code, 200)

        c2 = self.client.get("/messages/patient/contact", headers={"Authorization": f"Bearer {tok}"})
        self.assertTrue(c2.json()["assigned"])
        self.assertEqual(c2.json()["doctor_id"], doc_id)

    def test_06_reassignment_preserves_readonly_history_and_unread_count(self):
        # Register & approve two doctors: Dr. Alpha and Dr. Beta
        doc_a = self._register_doctor("alpha@example.com", "Dr. Alpha")
        doc_b = self._register_doctor("beta@example.com", "Dr. Beta")
        pending = self.client.get("/admin/pending-doctors", headers={"X-Admin-Key": "test-admin-key"}).json()
        da_id = next(d["doctor_id"] for d in pending if d["email"] == "alpha@example.com")
        db_id = next(d["doctor_id"] for d in pending if d["email"] == "beta@example.com")
        self.client.post(f"/admin/approve-doctor/{da_id}", headers={"X-Admin-Key": "test-admin-key"})
        self.client.post(f"/admin/approve-doctor/{db_id}", headers={"X-Admin-Key": "test-admin-key"})

        # Register unassigned patient -> Dr. Alpha claims them
        pat = self._register_patient("reassign@example.com", doctor_id=None, name="Reassign Pat").json()
        unassigned = self.client.get("/visits/doctor/unassigned-patients", headers={"Authorization": f"Bearer {doc_a['access_token']}"}).json()
        pat_id = next(p["patient_id"] for p in unassigned if p["patient_name"] == "Reassign Pat")
        claim = self.client.post(f"/visits/doctor/claim-patient/{pat_id}", headers={"Authorization": f"Bearer {doc_a['access_token']}"})
        self.assertEqual(claim.status_code, 200)

        # Upload a visit under Dr. Alpha
        fake_p1 = {
            "coverage_pct": 1.8, "severity_label": "MODERATE",
            "infection": {"score": 25.0, "level": "MILD INFECTION", "color": "#f39c12", "override": None},
            "wagner": {"grade": 1, "title": "Grade 1", "description": "Superficial", "color": "#f1c40f"},
            "features": {"Redness": 12.0, "Necrosis": 0.0, "Pus": 0.0, "Swelling": 8.0, "Irregularity": 10.0, "Size": 30},
            "image_quality": {"ok": True, "warnings": []},
            "images": {"overlay": "data:image/png;base64,AA==", "boundary": "data:image/png;base64,AA==", "mask": "data:image/png;base64,AA=="},
        }
        with patch("app.routers.visits_router.phase1.analyze", return_value=fake_p1):
            up = self.client.post(
                "/visits/upload",
                headers={"Authorization": f"Bearer {pat['access_token']}"},
                files={"file": ("wound.png", _make_png_bytes(), "image/png")},
                data={"notes": "Under Alpha", "phases": "phase1"},
            )
        self.assertEqual(up.status_code, 200)
        visit_token = up.json()["public_id"]

        # Dr. Alpha sends a message -> patient unread_count becomes 1 -> mark-read resets to 0
        self.client.post(f"/messages/doctor/send/{pat_id}", headers={"Authorization": f"Bearer {doc_a['access_token']}"}, json={"content": "Hi from Alpha"})
        s1 = self.client.get("/messages/patient/summary", headers={"Authorization": f"Bearer {pat['access_token']}"}).json()
        self.assertEqual(s1["unread_count"], 1)
        self.client.post("/messages/patient/mark-read", headers={"Authorization": f"Bearer {pat['access_token']}"})
        s2 = self.client.get("/messages/patient/summary", headers={"Authorization": f"Bearer {pat['access_token']}"}).json()
        self.assertEqual(s2["unread_count"], 0)

        # Patient switches to Dr. Beta
        sw = self.client.post("/auth/patient/change-doctor", headers={"Authorization": f"Bearer {pat['access_token']}"}, json={"doctor_id": db_id})
        self.assertEqual(sw.status_code, 200)

        # Dr. Alpha STILL sees the patient & historical visit/chat as read-only
        a_pts = self.client.get("/visits/doctor/patients", headers={"Authorization": f"Bearer {doc_a['access_token']}"}).json()
        a_pat_row = next(p for p in a_pts if p["patient_id"] == pat_id)
        self.assertFalse(a_pat_row["is_active_assignment"])

        a_visit = self.client.get(f"/visits/{visit_token}", headers={"Authorization": f"Bearer {doc_a['access_token']}"})
        self.assertEqual(a_visit.status_code, 200)
        self.assertFalse(a_visit.json()["can_edit"])

        a_thread = self.client.get(f"/messages/doctor/thread/{pat_id}", headers={"Authorization": f"Bearer {doc_a['access_token']}"})
        self.assertEqual(a_thread.status_code, 200)
        self.assertEqual(len(a_thread.json()), 1)

        # Dr. Alpha CANNOT update review notes or send new messages
        a_rev = self.client.post(f"/visits/{visit_token}/review", headers={"Authorization": f"Bearer {doc_a['access_token']}"}, json={"doctor_notes": "Should fail"})
        self.assertEqual(a_rev.status_code, 403)
        a_send = self.client.post(f"/messages/doctor/send/{pat_id}", headers={"Authorization": f"Bearer {doc_a['access_token']}"}, json={"content": "Blocked"})
        self.assertEqual(a_send.status_code, 404)

        # Patient uploads a NEW visit under Dr. Beta -> Dr. Alpha must NOT see Dr. Beta's new visit
        with patch("app.routers.visits_router.phase1.analyze", return_value=fake_p1):
            up2 = self.client.post(
                "/visits/upload",
                headers={"Authorization": f"Bearer {pat['access_token']}"},
                files={"file": ("wound2.png", _make_png_bytes(), "image/png")},
                data={"notes": "Under Beta", "phases": "phase1"},
            )
        self.assertEqual(up2.status_code, 200)
        new_token = up2.json()["public_id"]
        self.assertEqual(self.client.get(f"/visits/{new_token}", headers={"Authorization": f"Bearer {doc_a['access_token']}"}).status_code, 403)
        self.assertEqual(self.client.get(f"/visits/{new_token}", headers={"Authorization": f"Bearer {doc_b['access_token']}"}).status_code, 200)

    def test_07_doctor_patient_stack_order_lifo(self):
        doc = self._register_doctor("stackdoc@example.com", "Dr. Stack")
        pending = self.client.get("/admin/pending-doctors", headers={"X-Admin-Key": "test-admin-key"}).json()
        d_id = next(d["doctor_id"] for d in pending if d["email"] == "stackdoc@example.com")
        self.client.post(f"/admin/approve-doctor/{d_id}", headers={"X-Admin-Key": "test-admin-key"})

        # XYZ registers first, then ABC registers second -> ABC should be above XYZ
        xyz = self._register_patient("xyz@example.com", doctor_id=d_id, name="XYZ").json()
        import time
        time.sleep(0.02)
        abc = self._register_patient("abc@example.com", doctor_id=d_id, name="ABC").json()

        pts1 = self.client.get("/visits/doctor/patients", headers={"Authorization": f"Bearer {doc['access_token']}"}).json()
        self.assertEqual([p["patient_name"] for p in pts1], ["ABC", "XYZ"])

        # Now XYZ uploads a visit -> XYZ has latest activity and moves above ABC
        time.sleep(0.02)
        fake_p1 = {
            "coverage_pct": 1.2, "severity_label": "MODERATE",
            "infection": {"score": 20.0, "level": "MILD INFECTION", "color": "#f39c12", "override": None},
            "wagner": {"grade": 1, "title": "Grade 1", "description": "Superficial", "color": "#f1c40f"},
            "features": {"Redness": 10.0, "Necrosis": 0.0, "Pus": 0.0, "Swelling": 5.0, "Irregularity": 5.0, "Size": 20},
            "image_quality": {"ok": True, "warnings": []},
            "images": {"overlay": "data:image/png;base64,AA==", "boundary": "data:image/png;base64,AA==", "mask": "data:image/png;base64,AA=="},
        }
        with patch("app.routers.visits_router.phase1.analyze", return_value=fake_p1):
            up = self.client.post(
                "/visits/upload",
                headers={"Authorization": f"Bearer {xyz['access_token']}"},
                files={"file": ("wound.png", _make_png_bytes(), "image/png")},
                data={"notes": "Checkup", "phases": "phase1"},
            )
        self.assertEqual(up.status_code, 200)

        pts2 = self.client.get("/visits/doctor/patients", headers={"Authorization": f"Bearer {doc['access_token']}"}).json()
        self.assertEqual([p["patient_name"] for p in pts2], ["XYZ", "ABC"])
        self.assertEqual(pts2[0]["visit_count"], 1)
        self.assertEqual(pts2[0]["pending_count"], 1)
        self.assertIsNotNone(pts2[0]["latest_visit_at"])

    def test_08_peer_presence_online_and_offline_on_logout(self):
        doc = self._register_doctor("pres_doc@example.com", "Dr. Presence")
        pending = self.client.get("/admin/pending-doctors", headers={"X-Admin-Key": "test-admin-key"}).json()
        d_id = next(d["doctor_id"] for d in pending if d["email"] == "pres_doc@example.com")
        self.client.post(f"/admin/approve-doctor/{d_id}", headers={"X-Admin-Key": "test-admin-key"})

        pat = self._register_patient("pres_pat@example.com", doctor_id=d_id, name="Presence Pat").json()

        with self.client.websocket_connect(f"/ws/chat?token={pat['access_token']}") as ws_pat:
            ws_pat.send_json({"type": "watch", "peer_id": doc["user_id"]})
            p1 = ws_pat.receive_json()
            self.assertEqual(p1, {"type": "presence", "user_id": doc["user_id"], "online": False})

            with self.client.websocket_connect(f"/ws/chat?token={doc['access_token']}"):
                p2 = ws_pat.receive_json()
                self.assertEqual(p2, {"type": "presence", "user_id": doc["user_id"], "online": True})

            # Doctor disconnected / logged out -> patient gets online=False
            p3 = ws_pat.receive_json()
            self.assertEqual(p3, {"type": "presence", "user_id": doc["user_id"], "online": False})

    def test_09_doctor_unread_summary_for_offline_messages(self):
        doc = self._register_doctor("offdoc@example.com", "Dr. Offline")
        pending = self.client.get("/admin/pending-doctors", headers={"X-Admin-Key": "test-admin-key"}).json()
        d_id = next(d["doctor_id"] for d in pending if d["email"] == "offdoc@example.com")
        self.client.post(f"/admin/approve-doctor/{d_id}", headers={"X-Admin-Key": "test-admin-key"})

        pat = self._register_patient("offpat@example.com", doctor_id=d_id, name="Offline Pat").json()
        pts = self.client.get("/visits/doctor/patients", headers={"Authorization": f"Bearer {doc['access_token']}"}).json()
        pat_pid = pts[0]["patient_id"]

        # Patient sends 2 messages while doctor is offline
        self.client.post("/messages/patient/send", headers={"Authorization": f"Bearer {pat['access_token']}"}, json={"content": "Msg 1"})
        self.client.post("/messages/patient/send", headers={"Authorization": f"Bearer {pat['access_token']}"}, json={"content": "Msg 2"})

        # Doctor logs back in -> /messages/doctor/summary returns 2 unread & per-patient count
        s1 = self.client.get("/messages/doctor/summary", headers={"Authorization": f"Bearer {doc['access_token']}"}).json()
        self.assertEqual(s1["unread_count"], 2)
        self.assertEqual(s1["by_patient"].get(pat_pid), 2)

        # Marking read resets unread_count to 0
        self.client.post(f"/messages/doctor/mark-read/{pat_pid}", headers={"Authorization": f"Bearer {doc['access_token']}"})
        s2 = self.client.get("/messages/doctor/summary", headers={"Authorization": f"Bearer {doc['access_token']}"}).json()
        self.assertEqual(s2["unread_count"], 0)

    def test_10_multi_admin_and_admin_doctor_chat(self):
        ADMIN_KEY = os.environ["ADMIN_KEY"]
        ADMIN_INVITE_KEY = os.environ["ADMIN_INVITE_KEY"]

        # Master ADMIN_KEY and wrong keys must be rejected for admin registration when ADMIN_INVITE_KEY is set
        bad = self.client.post("/admin/register", json={
            "email": "badadmin@test.com",
            "password": "Password123!",
            "full_name": "Bad Admin",
            "admin_key": "wrong-key-xyz",
        })
        self.assertEqual(bad.status_code, 403)

        bad_master = self.client.post("/admin/register", json={
            "email": "badadmin2@test.com",
            "password": "Password123!",
            "full_name": "Bad Master",
            "admin_key": ADMIN_KEY,
        })
        self.assertEqual(bad_master.status_code, 403)

        # Invite key alone must not unlock X-Admin-Key routes
        self.assertEqual(
            self.client.get("/admin/pending-doctors", headers={"X-Admin-Key": ADMIN_INVITE_KEY}).status_code,
            403,
        )

        # Register two distinct admin accounts using ADMIN_INVITE_KEY
        a1_resp = self.client.post("/admin/register", json={
            "email": "admin1@test.com",
            "password": "Password123!",
            "full_name": "Verifier One",
            "admin_key": ADMIN_INVITE_KEY,
        })
        self.assertEqual(a1_resp.status_code, 200, a1_resp.text)
        a1 = a1_resp.json()
        self.assertEqual(a1["role"], "admin")

        a2_resp = self.client.post("/admin/register", json={
            "email": "admin2@test.com",
            "password": "Password123!",
            "full_name": "Verifier Two",
            "admin_key": ADMIN_INVITE_KEY,
        })
        self.assertEqual(a2_resp.status_code, 200, a2_resp.text)

        # Login with admin1 email/password
        login_resp = self.client.post("/admin/login", json={
            "email": "admin1@test.com",
            "password": "Password123!",
        })
        self.assertEqual(login_resp.status_code, 200, login_resp.text)
        a1_token = login_resp.json()["access_token"]
        a1_uid = login_resp.json()["user_id"]
        a1_hdr = {"Authorization": f"Bearer {a1_token}"}

        # Team endpoint returns both admins
        team_resp = self.client.get("/admin/team", headers=a1_hdr)
        self.assertEqual(team_resp.status_code, 200, team_resp.text)
        emails = {m["email"] for m in team_resp.json()}
        self.assertTrue({"admin1@test.com", "admin2@test.com"}.issubset(emails))

        # Register a pending doctor
        doc = self._register_doctor("pendingdoc_adminchat@test.com", "Dr Pending")
        doc_hdr = {"Authorization": f"Bearer {doc['access_token']}"}

        # Before any admin messages this doctor, /messages/doctor/admins must NOT expose any admins
        admins_before = self.client.get("/messages/doctor/admins", headers=doc_hdr)
        self.assertEqual(admins_before.status_code, 200, admins_before.text)
        self.assertEqual(admins_before.json(), [])

        # Find doctor public id from admin pending list via Bearer admin JWT
        pending = self.client.get("/admin/pending-doctors", headers=a1_hdr)
        self.assertEqual(pending.status_code, 200, pending.text)
        doc_row = next(d for d in pending.json() if d["email"] == "pendingdoc_adminchat@test.com")
        doc_pid = doc_row["doctor_id"]

        # Admin1 sends verification message to pending doctor via REST
        m1 = self.client.post(f"/messages/admin/send/{doc_pid}", json={"content": "Please confirm your hospital affiliation."}, headers=a1_hdr)
        self.assertEqual(m1.status_code, 200, m1.text)

        # Doctor sees ONLY Admin1 (not Admin2) in /messages/doctor/admins, without exposing admin emails
        admins_list = self.client.get("/messages/doctor/admins", headers=doc_hdr)
        self.assertEqual(admins_list.status_code, 200, admins_list.text)
        a_rows = admins_list.json()
        self.assertEqual([x["user_id"] for x in a_rows], [a1_uid])
        self.assertNotIn("email", a_rows[0])

        ds1 = self.client.get("/messages/doctor/summary", headers=doc_hdr).json()
        self.assertGreaterEqual(ds1["by_admin"].get(str(a1_uid), ds1["by_admin"].get(a1_uid, 0)), 1)
        self.assertGreaterEqual(ds1["unread_count"], 1)

        # Doctor reads thread, marks read, and replies via WebSocket
        th = self.client.get(f"/messages/doctor/admin-thread/{a1_uid}", headers=doc_hdr)
        self.assertEqual(th.status_code, 200, th.text)
        self.assertTrue(any("hospital affiliation" in m["content"] for m in th.json()))

        self.client.post(f"/messages/doctor/mark-read-admin/{a1_uid}", headers=doc_hdr)
        ds2 = self.client.get("/messages/doctor/summary", headers=doc_hdr).json()
        self.assertEqual(ds2["by_admin"].get(str(a1_uid), ds2["by_admin"].get(a1_uid, 0)), 0)

        with self.client.websocket_connect(f"/ws/chat?token={a1_token}") as ws_adm:
            with self.client.websocket_connect(f"/ws/chat?token={doc['access_token']}") as ws_doc:
                ws_doc.send_json({"to_user_id": a1_uid, "content": "Confirmed, St Mary Hospital."})
                delivered = ws_adm.receive_json()
                self.assertEqual(delivered.get("content"), "Confirmed, St Mary Hospital.")
                self.assertEqual(delivered.get("sender_id"), doc["user_id"])

        # Admin marks thread read and verifies REST + unread summary works cleanly
        m2 = self.client.post(
            f"/messages/doctor/admin-send/{a1_uid}",
            json={"content": "Attaching MCI reference number."},
            headers=doc_hdr,
        )
        self.assertEqual(m2.status_code, 200, m2.text)

        asum = self.client.get("/messages/admin/summary", headers=a1_hdr).json()
        self.assertGreaterEqual(asum["by_doctor"].get(doc_pid, 0), 1)

        ath = self.client.get(f"/messages/admin/doctor-thread/{doc_pid}", headers=a1_hdr)
        self.assertEqual(ath.status_code, 200, ath.text)
        self.assertTrue(any("St Mary Hospital" in m["content"] for m in ath.json()))
        self.assertTrue(any("MCI reference" in m["content"] for m in ath.json()))

        self.client.post(f"/messages/admin/mark-read/{doc_pid}", headers=a1_hdr)
        asum2 = self.client.get("/messages/admin/summary", headers=a1_hdr).json()
        self.assertEqual(asum2["by_doctor"].get(doc_pid, 0), 0)

        # Pending doctor uploads license late and admin can view it
        up_lic = self.client.post(
            "/auth/doctor/upload-license",
            headers=doc_hdr,
            files={"file": ("license.png", _make_png_bytes(), "image/png")},
        )
        self.assertEqual(up_lic.status_code, 200, up_lic.text)
        pending2 = self.client.get("/admin/pending-doctors", headers=a1_hdr).json()
        doc_row2 = next(d for d in pending2 if d["doctor_id"] == doc_pid)
        self.assertTrue(doc_row2["has_license_doc"])
        lic_res = self.client.get(f"/admin/doctor-license/{doc_pid}", headers=a1_hdr)
        self.assertEqual(lic_res.status_code, 200, lic_res.text)
        self.assertGreater(len(lic_res.content), 0)

        appr = self.client.post(f"/admin/approve-doctor/{doc_pid}", headers=a1_hdr)
        self.assertEqual(appr.status_code, 200, appr.text)
        self.assertEqual(appr.json().get("status"), "approved")

    def test_11_smtp_notifications_on_rest_and_approval(self):
        ADMIN_INVITE_KEY = os.environ["ADMIN_INVITE_KEY"]
        adm = self.client.post("/admin/register", json={
            "email": "smtpadm@test.com",
            "password": "Password123!",
            "full_name": "SMTP Admin",
            "admin_key": ADMIN_INVITE_KEY,
        }).json()
        adm_hdr = {"Authorization": f"Bearer {adm['access_token']}"}
        doc = self._register_doctor("smtpdoc@test.com", "Dr SMTP")
        pending = self.client.get("/admin/pending-doctors", headers=adm_hdr).json()
        doc_pid = next(d["doctor_id"] for d in pending if d["email"] == "smtpdoc@test.com")

        smtp_env = {
            "SMTP_HOST": "smtp.example.com",
            "SMTP_PORT": "",
            "SMTP_USER": "sender@example.com",
            "SMTP_PASS": "app-pass-16-chars",
            "FROM_EMAIL": "",
        }
        with patch.dict(os.environ, smtp_env), patch("app.email_utils.smtplib.SMTP") as mock_smtp:
            srv = mock_smtp.return_value.__enter__.return_value
            r1 = self.client.post(f"/messages/admin/send/{doc_pid}", json={"content": "Verify certificate."}, headers=adm_hdr)
            self.assertEqual(r1.status_code, 200)
            r2 = self.client.post(f"/admin/approve-doctor/{doc_pid}", headers=adm_hdr)
            self.assertEqual(r2.status_code, 200)

            self.assertEqual(mock_smtp.call_count, 2)
            mock_smtp.assert_any_call("smtp.example.com", 587, timeout=10)
            self.assertEqual(srv.starttls.call_count, 2)
            self.assertEqual(srv.login.call_count, 2)
            self.assertEqual(srv.sendmail.call_count, 2)
            recipients = [c.args[1][0] for c in srv.sendmail.call_args_list]
            self.assertEqual(recipients, ["smtpdoc@test.com", "smtpdoc@test.com"])
            self.assertIn("From: DFU Analyser <sender@example.com>", srv.sendmail.call_args_list[0].args[2])

            # Register patient under approved doctor, upload scan -> emails doctor, then review -> emails patient
            pat = self._register_patient("smtppat@test.com", doctor_id=doc_pid, name="SMTP Patient").json()
            fake_p1 = {
                "coverage_pct": 1.2, "severity_label": "MILD",
                "infection": {"score": 15.0, "level": "LOW", "color": "#2ecc71", "override": None},
                "wagner": {"grade": 1, "title": "Grade 1", "description": "Superficial", "color": "#f1c40f"},
                "features": {"Redness": 5.0, "Necrosis": 0.0, "Pus": 0.0, "Swelling": 2.0, "Irregularity": 5.0, "Size": 10},
                "image_quality": {"ok": True, "warnings": []},
                "images": {"overlay": "data:image/png;base64,AA==", "boundary": "data:image/png;base64,AA==", "mask": "data:image/png;base64,AA=="},
            }
            with patch("app.routers.visits_router.phase1.analyze", return_value=fake_p1):
                up = self.client.post(
                    "/visits/upload",
                    headers={"Authorization": f"Bearer {pat['access_token']}"},
                    files={"file": ("wound.png", _make_png_bytes(), "image/png")},
                    data={"notes": "Sore heel", "phases": "phase1"},
                )
            self.assertEqual(up.status_code, 200, up.text)
            v_pid = up.json()["public_id"]

            rev = self.client.post(
                f"/visits/{v_pid}/review",
                headers={"Authorization": f"Bearer {doc['access_token']}"},
                json={"doctor_notes": "Keep clean", "mask_confirmed": True, "review_status": "reviewed"},
            )
            self.assertEqual(rev.status_code, 200, rev.text)

            all_recipients = [c.args[1][0] for c in srv.sendmail.call_args_list]
            self.assertEqual(all_recipients, ["smtpdoc@test.com", "smtpdoc@test.com", "smtpdoc@test.com", "smtppat@test.com"])

            import email as py_email
            def _parts(raw_mime):
                m = py_email.message_from_string(raw_mime)
                return [p.get_payload(decode=True).decode("utf-8") for p in m.get_payload()]

            adm_msg_plain, adm_msg_html = _parts(srv.sendmail.call_args_list[0].args[2])
            self.assertIn("Verification", adm_msg_plain)
            self.assertIn("Clinician Verification Message", adm_msg_html)

            rev_plain, rev_html = _parts(srv.sendmail.call_args_list[3].args[2])
            self.assertIn("Approved / Confirmed", rev_plain)
            self.assertIn("Your Wound Scan Review is Ready", rev_html)

            # Doctor <-> Patient REST messages send distinct role-tailored emails
            pat_row = self.client.get("/visits/doctor/patients", headers={"Authorization": f"Bearer {doc['access_token']}"}).json()[0]
            self.client.post(f"/messages/doctor/send/{pat_row['patient_id']}", json={"content": "Looks good!"}, headers={"Authorization": f"Bearer {doc['access_token']}"})
            self.client.post("/messages/patient/send", json={"content": "Thank you doctor!"}, headers={"Authorization": f"Bearer {pat['access_token']}"})

            self.assertEqual(srv.sendmail.call_count, 6)
            d2p_plain, _ = _parts(srv.sendmail.call_args_list[4].args[2])
            p2d_plain, _ = _parts(srv.sendmail.call_args_list[5].args[2])
            self.assertIn("Patient Portal", d2p_plain)
            self.assertIn("Clinician Portal", p2d_plain)

    def test_12_progression_direct_photo_upload_compare_and_simulate(self):
        pat = self._register_patient("uploadprog@example.com", doctor_id=None, name="Upload Prog").json()
        hdr = {"Authorization": f"Bearer {pat['access_token']}"}

        fake_old = {
            "coverage_pct": 5.0, "severity_label": "SEVERE",
            "infection": {"score": 60.0, "level": "MODERATE INFECTION", "color": "#e67e22", "override": None,
                          "features": {"Size": 60, "Swelling": 25.0, "Redness": 40.0, "Necrosis": 20.0, "Slough": 15.0, "Granulation": 10.0}},
            "wagner": {"grade": 2, "confidence": 90.0, "title": "Grade 2", "description": "Deep", "color": "#e67e22"},
            "features": {"Size": 60, "Swelling": 25.0, "Redness": 40.0, "Necrosis": 20.0, "Slough": 15.0, "Granulation": 10.0},
            "image_quality": {"ok": True, "warnings": []},
            "images": {"overlay": "data:image/png;base64,AA==", "boundary": "data:image/png;base64,AA==", "mask": "data:image/png;base64,AA==", "tissue": "data:image/png;base64,AA=="},
        }
        fake_new = {
            "coverage_pct": 2.0, "severity_label": "MODERATE",
            "infection": {"score": 30.0, "level": "MILD INFECTION", "color": "#f1c40f", "override": None,
                          "features": {"Size": 30, "Swelling": 10.0, "Redness": 20.0, "Necrosis": 5.0, "Slough": 5.0, "Granulation": 35.0}},
            "wagner": {"grade": 1, "confidence": 94.0, "title": "Grade 1", "description": "Superficial", "color": "#f1c40f"},
            "features": {"Size": 30, "Swelling": 10.0, "Redness": 20.0, "Necrosis": 5.0, "Slough": 5.0, "Granulation": 35.0},
            "image_quality": {"ok": True, "warnings": []},
            "images": {"overlay": "data:image/png;base64,AA==", "boundary": "data:image/png;base64,AA==", "mask": "data:image/png;base64,AA==", "tissue": "data:image/png;base64,AA=="},
        }
        with patch("app.routers.visits_router.phase2.analyze", side_effect=[fake_old, fake_new]):
            cmp_res = self.client.post(
                "/visits/compare-upload",
                headers=hdr,
                files={
                    "old_file": ("before.png", _make_png_bytes(), "image/png"),
                    "new_file": ("after.png", _make_png_bytes(), "image/png"),
                },
                data={"phase": "phase2"},
            )
        self.assertEqual(cmp_res.status_code, 200, cmp_res.text)
        body = cmp_res.json()
        self.assertEqual(body["phase"], "phase2")
        self.assertEqual(body["old_visit"]["label"], "before.png")
        self.assertEqual(body["new_visit"]["label"], "after.png")
        self.assertEqual(body["verdict"]["status"], "HEALING WELL")
        self.assertEqual(body["deltas"]["wagner"]["delta"], -1)

        fake_sim = {
            "critical": False,
            "clinical_decision": {"critical": False, "level": "ROUTINE", "color": "#27ae60", "advice": "Monitor weekly."},
            "wagner": {"grade": 1, "title": "Grade 1", "description": "Superficial", "color": "#f1c40f"},
            "infection": {"score": 15.0, "level": "NONE / MINIMAL", "color": "#27ae60", "override": None},
            "coverage_pct": 1.5,
            "features": {"Redness": 10.0, "Necrosis": 0.0, "Pus": 0.0, "Swelling": 5.0, "Irregularity": 5.0, "Size": 30},
            "healing_timeline": [{"day": 0, "coverage_pct": 1.5, "change_pct": 0.0, "overlay": "data:image/png;base64,AA=="}],
            "worsening_timeline": [{"day": 0, "coverage_pct": 1.5, "change_pct": 0.0, "overlay": "data:image/png;base64,AA=="}],
            "healing_alert": {"level": "GOOD HEALING", "color": "#27ae60", "advice": "Continue care.", "urgency": "None"},
            "worsening_alert": {"level": "STABLE", "color": "#f39c12", "advice": "Monitor.", "urgency": "Low"},
        }
        with patch("app.routers.visits_router.phase1.simulate_progression", return_value=fake_sim):
            sim_res = self.client.post(
                "/visits/simulate-upload",
                headers=hdr,
                files={"file": ("single.png", _make_png_bytes(), "image/png")},
            )
        self.assertEqual(sim_res.status_code, 200, sim_res.text)
        self.assertEqual(sim_res.json()["coverage_pct"], 1.5)


if __name__ == "__main__":
    unittest.main()
