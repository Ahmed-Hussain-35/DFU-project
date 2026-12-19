function AdminPanel({initialToken=null, initialName=null, initialUserId=null, onParentLogout=null}){
  const [authMode, setAuthMode] = useState("login"); // "login" | "register" | "key"
  const [adminToken, setAdminToken] = useState(initialToken || sessionStorage.getItem("dfu_admin_token"));
  const [adminName, setAdminName] = useState(initialName || sessionStorage.getItem("dfu_admin_name") || "Admin");
  const [adminUserId, setAdminUserId] = useState(initialUserId || (sessionStorage.getItem("dfu_admin_uid") ? Number(sessionStorage.getItem("dfu_admin_uid")) : null));
  const [adminKey, setAdminKey] = useState("");
  const [unlockedByKey, setUnlockedByKey] = useState(false);

  const [form, setForm] = useState({ email:"", password:"", full_name:"", admin_key:"" });
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);

  const [pending, setPending] = useState([]);
  const [verified, setVerified] = useState([]);
  const [team, setTeam] = useState([]);
  const [activeTab, setActiveTab] = useState(() => {
    const t = getQueryParam("tab");
    return ["doctors", "chat", "team"].includes(t) ? t : "doctors";
  });
  const isAdminQuery = getQueryParam("admin") === "1";

  const goTab = useCallback((nextTab, opts = {}) => {
    const { replace = false } = opts;
    setActiveTab(nextTab);
    syncRoute(isAdminQuery ? { admin: "1", tab: nextTab } : { tab: nextTab }, { replace });
  }, [isAdminQuery]);

  useEffect(() => {
    if (!unlocked) return;
    if (!getQueryParam("tab")) syncRoute(isAdminQuery ? { admin: "1", tab: activeTab } : { tab: activeTab }, { replace: true });
    const onPop = () => {
      const t = getQueryParam("tab");
      setActiveTab(["doctors", "chat", "team"].includes(t) ? t : "doctors");
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, [unlocked, isAdminQuery]);
  const [selectedDoctorId, setSelectedDoctorId] = useState(null);
  const [unreadTotal, setUnreadTotal] = useState(0);
  const [unreadByDoctor, setUnreadByDoctor] = useState({});
  const [inviteForm, setInviteForm] = useState({ full_name:"", email:"", password:"", admin_key:"" });
  const [inviteMsg, setInviteMsg] = useState(null);
  const [licensePreview, setLicensePreview] = useState(null);

  const unlocked = Boolean(adminToken || unlockedByKey);

  const authHeaders = useCallback(() => {
    if (adminToken) return { Authorization: "Bearer " + adminToken };
    return { "X-Admin-Key": adminKey };
  }, [adminToken, adminKey]);

  const loadAll = useCallback(async () => {
    if (!unlocked) return;
    try {
      const hdrs = authHeaders();
      const [pRes, vRes, tRes] = await Promise.all([
        fetch(API + "/admin/pending-doctors", { headers: hdrs }),
        fetch(API + "/admin/verified-doctors", { headers: hdrs }),
        fetch(API + "/admin/team", { headers: hdrs }),
      ]);
      if (!pRes.ok) throw new Error("Admin session invalid or expired");
      const pList = await pRes.json();
      const vList = vRes.ok ? await vRes.json() : [];
      const tList = tRes.ok ? await tRes.json() : [];
      setPending(pList);
      setVerified(vList);
      setTeam(tList);
      const allDocs = [...pList, ...vList];
      if (allDocs.length > 0 && !selectedDoctorId) {
        setSelectedDoctorId(allDocs[0].doctor_id);
      }
    } catch (e) {
      setError(e.message);
    }
  }, [unlocked, authHeaders, selectedDoctorId]);

  const loadMsgSummary = useCallback(async () => {
    if (!adminToken) return;
    try {
      const r = await fetch(API + "/messages/admin/summary", { headers: { Authorization: "Bearer " + adminToken } });
      if (r.ok) {
        const d = await r.json();
        setUnreadTotal(d.unread_count || 0);
        setUnreadByDoctor(d.by_doctor || {});
      }
    } catch (_) {}
  }, [adminToken]);

  useEffect(() => {
    if (!unlocked) return;
    loadAll();
    loadMsgSummary();
    const timer = setInterval(loadMsgSummary, 10000);
    return () => clearInterval(timer);
  }, [unlocked, loadAll, loadMsgSummary]);

  // Background WS for live unread count when an admin account is signed in
  useEffect(() => {
    if (!adminToken || !adminUserId) return;
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/ws/chat?token=${encodeURIComponent(adminToken)}`);
    ws.onmessage = (e) => {
      try {
        const d = JSON.parse(e.data);
        if (d.type === "presence" || !d.id) return;
        if (Number(d.sender_id) !== Number(adminUserId)) {
          loadMsgSummary();
        }
      } catch (_) {}
    };
    return () => ws.close();
  }, [adminToken, adminUserId, loadMsgSummary]);

  useEffect(() => {
    if (activeTab !== "chat" || !adminToken || !selectedDoctorId) return;
    fetch(API + `/messages/admin/mark-read/${encodeURIComponent(selectedDoctorId)}`, {
      method: "POST", headers: { Authorization: "Bearer " + adminToken }
    }).then(() => loadMsgSummary()).catch(() => {});
  }, [activeTab, selectedDoctorId, adminToken, loadMsgSummary]);

  const saveAdminSession = (data) => {
    sessionStorage.setItem("dfu_admin_token", data.access_token);
    sessionStorage.setItem("dfu_admin_name", data.full_name || "Admin");
    sessionStorage.setItem("dfu_admin_uid", String(data.user_id));
    setAdminToken(data.access_token);
    setAdminName(data.full_name || "Admin");
    setAdminUserId(data.user_id);
  };

  const handleAdminAuth = async (e) => {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      if (authMode === "key") {
        const res = await fetch(API + "/admin/pending-doctors", { headers: { "X-Admin-Key": adminKey } });
        if (!res.ok) throw new Error("Wrong admin key");
        setPending(await res.json());
        setUnlockedByKey(true);
      } else if (authMode === "register") {
        const res = await fetch(API + "/admin/register", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(form),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Registration failed");
        saveAdminSession(data);
      } else {
        const res = await fetch(API + "/admin/login", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ email: form.email, password: form.password }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Login failed");
        saveAdminSession(data);
      }
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  const adminLogout = () => {
    sessionStorage.removeItem("dfu_admin_token");
    sessionStorage.removeItem("dfu_admin_name");
    sessionStorage.removeItem("dfu_admin_uid");
    setAdminToken(null);
    setAdminUserId(null);
    setUnlockedByKey(false);
    setAdminKey("");
    syncRoute(isAdminQuery ? { admin: "1" } : {}, { replace: true });
    if (onParentLogout) onParentLogout();
  };

  const approve = async (id) => {
    await fetch(API + `/admin/approve-doctor/${encodeURIComponent(id)}`, { method: "POST", headers: authHeaders() });
    loadAll();
  };

  const reject = async (id) => {
    await fetch(API + `/admin/reject-doctor/${encodeURIComponent(id)}`, { method: "POST", headers: authHeaders() });
    loadAll();
  };

  const closeLicensePreview = () => {
    setLicensePreview(prev => {
      if (prev && prev.url) URL.revokeObjectURL(prev.url);
      return null;
    });
  };

  const viewDocument = async (doc) => {
    setError(null);
    setLicensePreview({ doctorName: doc.full_name, doctorId: doc.doctor_id, url: null, mime: "", loading: true });
    try {
      const res = await fetch(API + `/admin/doctor-license/${encodeURIComponent(doc.doctor_id)}`, { headers: authHeaders() });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || "Could not load license document");
      }
      const blob = await res.blob();
      const mime = (blob.type || res.headers.get("content-type") || "").toLowerCase();
      const url = URL.createObjectURL(blob);
      setLicensePreview({ doctorName: doc.full_name, doctorId: doc.doctor_id, url, mime, loading: false });
    } catch (e) {
      setLicensePreview(null);
      setError(e.message || "Failed to load license document");
    }
  };

  const createAdditionalAdmin = async (e) => {
    e.preventDefault();
    setInviteMsg(null);
    const res = await fetch(API + "/admin/register", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(inviteForm),
    });
    const data = await res.json();
    if (!res.ok) {
      setInviteMsg({ ok: false, text: data.detail || "Failed to create admin" });
      return;
    }
    setInviteMsg({ ok: true, text: `Admin account created for ${data.email}` });
    setInviteForm({ full_name: "", email: "", password: "", admin_key: "" });
    loadAll();
  };

  if (!unlocked) {
    return (
      <div className="auth-center">
        <div className="card authcard" style={{ maxWidth: 430 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 18 }}>
            <BrandMark />
            <span className="brand-badge">Admin</span>
          </div>
          <div className="seg-toggle" style={{ width: "100%", marginBottom: 20 }}>
            <button type="button" className="seg-btn" style={{ flex: 1, padding: "8px 10px" }} aria-selected={authMode === "login"} onClick={() => { setAuthMode("login"); setError(null); }}>Sign In</button>
            <button type="button" className="seg-btn" style={{ flex: 1, padding: "8px 10px" }} aria-selected={authMode === "register"} onClick={() => { setAuthMode("register"); setError(null); }}>New Admin</button>
            <button type="button" className="seg-btn" style={{ flex: 1, padding: "8px 10px" }} aria-selected={authMode === "key"} onClick={() => { setAuthMode("key"); setError(null); }}>Key Only</button>
          </div>

          {error && <div className="err">{error}</div>}
          <form onSubmit={handleAdminAuth}>
            {authMode === "key" ? (
              <input id="admin_key_input" name="admin_key" placeholder="Master Admin Key" type="password" value={adminKey} onChange={e => setAdminKey(e.target.value)} required />
            ) : (
              <>
                {authMode === "register" && (
                  <input id="admin_full_name" name="full_name" placeholder="Admin full name" value={form.full_name} onChange={e => setForm({ ...form, full_name: e.target.value })} required />
                )}
                <input id="admin_email" name="email" type="email" placeholder="Admin email" value={form.email} onChange={e => setForm({ ...form, email: e.target.value })} required />
                <input id="admin_password" name="password" type="password" placeholder="Password" value={form.password} onChange={e => setForm({ ...form, password: e.target.value })} required />
                {authMode === "register" && (
                  <input id="admin_invite_key" name="admin_key" type="password" placeholder="Admin Invite Key" value={form.admin_key} onChange={e => setForm({ ...form, admin_key: e.target.value })} required />
                )}
              </>
            )}
            <button className="primary" style={{ width: "100%" }} disabled={busy}>
              {busy ? "Please wait..." : (authMode === "register" ? "Create Admin Account" : (authMode === "key" ? "Unlock with Key" : "Sign In"))}
            </button>
          </form>
        </div>
      </div>
    );
  }

  const allDoctors = [...pending, ...verified];
  const selectedDoc = allDoctors.find(d => d.doctor_id === selectedDoctorId);

  return (
    <div style={{ minHeight: "100vh", display: "flex", flexDirection: "column" }}>
      <header className="topnav">
        <div className="topnav-inner">
          <div className="nav-brand" onClick={() => goTab("doctors")}>
            <BrandMark />
            <span className="brand-badge">Admin</span>
          </div>

          <nav className="nav-links">
            <button className={`nav-link ${activeTab === "doctors" ? "active" : ""}`} onClick={() => goTab("doctors")}>
              Verifications {pending.length > 0 && <span className="nav-pill-count">{pending.length}</span>}
            </button>
            <button className={`nav-link ${activeTab === "chat" ? "active" : ""}`} onClick={() => goTab("chat")}>
              Doctor Chat {unreadTotal > 0 && <span className="nav-pill-count">{unreadTotal}</span>}
            </button>
            <button className={`nav-link ${activeTab === "team" ? "active" : ""}`} onClick={() => goTab("team")}>
              Admin Team ({team.length})
            </button>
          </nav>

          <AccountMenu
            name={adminToken ? adminName : "Key Session"}
            subtitle={adminToken ? "Administrator" : "Read/Approve via Key"}
            onLogout={adminLogout}
          />
        </div>
      </header>

      <main className="main-area">
        {error && <div className="err" style={{ marginBottom: 18 }}>{error}</div>}
        {activeTab === "doctors" && (
          <div>
            <div className="page-head">
              <div>
                <h2>Clinician Verification</h2>
                <p>Review medical license records, message applicants directly, and approve or revoke access.</p>
              </div>
              <button className="ghost" onClick={loadAll}>Refresh</button>
            </div>

            <div className="bento-3">
              <div className="bento-card"><div className="eyebrow">Pending Review</div><div style={{ fontSize: 30, fontWeight: 700, color: "var(--teal)" }} className="mono">{pending.length}</div></div>
              <div className="bento-card"><div className="eyebrow">Verified Doctors</div><div style={{ fontSize: 30, fontWeight: 700 }} className="mono">{verified.length}</div></div>
              <div className="bento-card"><div className="eyebrow">Admin Accounts</div><div style={{ fontSize: 30, fontWeight: 700 }} className="mono">{team.length}</div></div>
            </div>

            <div className="card" style={{ padding: 20, marginBottom: 20 }}>
              <div className="eyebrow">Pending Doctor Verifications ({pending.length})</div>
              {pending.length === 0 && <p style={{ color: "var(--ink-faint)", fontSize: 13.5, margin: 0 }}>No pending doctors.</p>}
              {pending.map(d => (
                <div key={d.doctor_id} className="hist-item" style={{ gridTemplateColumns: "1fr auto", alignItems: "center" }}>
                  <div>
                    <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                      <span style={{ fontWeight: 700, fontSize: 15 }}>Dr. {d.full_name}</span>
                      <span className="mono" style={{ fontSize: 12, color: "var(--teal)" }}>#{d.doctor_id}</span>
                      <span style={{ fontSize: 12.5, color: "var(--ink-dim)" }}>({d.email})</span>
                    </div>
                    <div style={{ fontSize: 12.5, color: "var(--ink-dim)", marginTop: 4 }}>
                      License: <b style={{ color: "var(--ink)" }}>{d.license_number || "—"}</b> · Council: <b style={{ color: "var(--ink)" }}>{d.medical_council || "—"}</b>
                    </div>
                  </div>
                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                    <button className="ghost" onClick={() => viewDocument(d)} disabled={!d.has_license_doc}>
                      {d.has_license_doc ? "View License" : "No License Uploaded"}
                    </button>
                    <button className="ghost" onClick={() => { setSelectedDoctorId(d.doctor_id); goTab("chat"); }}>Message</button>
                    <button className="primary" onClick={() => approve(d.doctor_id)}>Approve</button>
                  </div>
                </div>
              ))}
            </div>

            <div className="card" style={{ padding: 20 }}>
              <div className="eyebrow">Verified Doctors ({verified.length})</div>
              {verified.length === 0 && <p style={{ color: "var(--ink-faint)", fontSize: 13.5, margin: 0 }}>No verified doctors yet.</p>}
              {verified.map(d => (
                <div key={d.doctor_id} className="hist-item" style={{ gridTemplateColumns: "1fr auto", alignItems: "center" }}>
                  <div>
                    <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                      <span style={{ fontWeight: 700, fontSize: 15 }}>Dr. {d.full_name}</span>
                      <span className="mono" style={{ fontSize: 12, color: "var(--teal)" }}>#{d.doctor_id}</span>
                      <span style={{ fontSize: 12.5, color: "var(--ink-dim)" }}>({d.email})</span>
                    </div>
                    <div style={{ fontSize: 12.5, color: "var(--ink-dim)", marginTop: 4 }}>
                      License: {d.license_number || "—"} · Council: {d.medical_council || "—"}
                    </div>
                  </div>
                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                    <button className="ghost" onClick={() => viewDocument(d)} disabled={!d.has_license_doc}>
                      {d.has_license_doc ? "View License" : "No License Uploaded"}
                    </button>
                    <button className="ghost" onClick={() => { setSelectedDoctorId(d.doctor_id); goTab("chat"); }}>Message</button>
                    <button className="ghost" style={{ color: "#ff7b7b" }} onClick={() => reject(d.doctor_id)}>Revoke</button>
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}

        {activeTab === "chat" && (
          <div>
            <div className="page-head">
              <div>
                <h2>Doctor Verification Chat</h2>
                <p>Directly question pending or verified clinicians about their medical credentials.</p>
              </div>
            </div>
            {!adminToken ? (
              <div className="card" style={{ padding: 24 }}>
                <div className="warn" style={{ marginTop: 0 }}>
                  You unlocked with a raw Master Key. Sign out and sign in with an <b>Admin Account</b> (or create one under the Admin Team tab) to message doctors directly.
                </div>
              </div>
            ) : (
              <div className="split-chat">
                <div className="card chat-roster">
                  <div className="eyebrow" style={{ padding: "4px 6px 0" }}>Clinicians ({allDoctors.length})</div>
                  {allDoctors.length === 0 && <p style={{ color: "var(--ink-faint)", fontSize: 13, margin: 6 }}>No doctors registered yet.</p>}
                  {allDoctors.map(d => {
                    const u = unreadByDoctor[d.doctor_id] || 0;
                    return (
                      <button
                        key={d.doctor_id}
                        className={`roster-item ${selectedDoctorId === d.doctor_id ? "active" : ""}`}
                        onClick={() => setSelectedDoctorId(d.doctor_id)}
                      >
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                          <span style={{ fontWeight: 600, fontSize: 13.5 }}>Dr. {d.full_name}</span>
                          {u > 0 && <span className="nav-pill-count">{u}</span>}
                        </div>
                        <div style={{ fontSize: 11.5, color: "var(--ink-dim)", marginTop: 3 }}>
                          #{d.doctor_id} · {d.is_verified ? "Verified" : "Pending"}
                        </div>
                      </button>
                    );
                  })}
                </div>
                <ChatPanel
                  fetchUrl={selectedDoc ? `/messages/admin/doctor-thread/${encodeURIComponent(selectedDoc.doctor_id)}` : null}
                  token={adminToken}
                  myUserLabel={adminName}
                  myUserId={adminUserId}
                  otherUserId={selectedDoc ? selectedDoc.doctor_user_id : null}
                  title={selectedDoc ? `Dr. ${selectedDoc.full_name} (${selectedDoc.is_verified ? "Verified" : "Pending"})` : "Select a clinician"}
                  height={540}
                />
              </div>
            )}
          </div>
        )}

        {activeTab === "team" && (
          <div>
            <div className="page-head">
              <div>
                <h2>Admin Team</h2>
                <p>Manage multiple administrator accounts authorized to verify and message clinicians.</p>
              </div>
            </div>
            <div className="main-grid">
              <div className="card" style={{ padding: 22 }}>
                <div className="eyebrow">Active Administrators ({team.length})</div>
                {team.length === 0 && <p style={{ color: "var(--ink-faint)", fontSize: 13.5, margin: 0 }}>No individual admin accounts created yet. Create one on the right.</p>}
                {team.map(a => (
                  <div key={a.user_id} className="hist-item" style={{ gridTemplateColumns: "80px 1fr 1fr" }}>
                    <span className="mono">#{a.user_id}</span>
                    <span style={{ fontWeight: 600 }}>{a.full_name}</span>
                    <span style={{ color: "var(--ink-dim)", fontSize: 13 }}>{a.email}</span>
                  </div>
                ))}
              </div>
              <div className="card" style={{ padding: 22 }}>
                <div className="eyebrow">Add New Admin Account</div>
                <form onSubmit={createAdditionalAdmin}>
                  <input placeholder="Full name" value={inviteForm.full_name} onChange={e => setInviteForm({ ...inviteForm, full_name: e.target.value })} required />
                  <input type="email" placeholder="Email address" value={inviteForm.email} onChange={e => setInviteForm({ ...inviteForm, email: e.target.value })} required />
                  <input type="password" placeholder="Password (min. 6 chars)" value={inviteForm.password} onChange={e => setInviteForm({ ...inviteForm, password: e.target.value })} required />
                  <input type="password" placeholder="Admin Invite Key" value={inviteForm.admin_key} onChange={e => setInviteForm({ ...inviteForm, admin_key: e.target.value })} required />
                  <button className="primary" style={{ width: "100%" }}>Create Admin</button>
                </form>
                {inviteMsg && <p style={{ fontSize: 13, color: inviteMsg.ok ? "#30d158" : "#ff8a8a", marginTop: 12, marginBottom: 0 }}>{inviteMsg.text}</p>}
              </div>
            </div>
          </div>
        )}
      </main>

      {licensePreview && (
        <div className="modal-backdrop" onClick={closeLicensePreview}>
          <div className="modal-box" style={{ maxWidth: 820 }} onClick={e => e.stopPropagation()}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, marginBottom: 14, flexWrap: "wrap" }}>
              <div>
                <h3 style={{ margin: 0, fontSize: 19, fontWeight: 700 }}>Dr. {licensePreview.doctorName} — License Document</h3>
                <div className="mono" style={{ fontSize: 12, color: "var(--teal)", marginTop: 3 }}>#{licensePreview.doctorId}</div>
              </div>
              <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
                {licensePreview.url && (
                  <a className="ghost" href={licensePreview.url} target="_blank" rel="noopener noreferrer" download={`license-${licensePreview.doctorId}`} style={{ textDecoration: "none", padding: "8px 12px", borderRadius: 10 }}>
                    Download
                  </a>
                )}
                <button type="button" className="ghost" onClick={closeLicensePreview}>✕</button>
              </div>
            </div>
            {licensePreview.loading ? (
              <div style={{ padding: 40, textAlign: "center", color: "var(--ink-dim)" }}>Loading document...</div>
            ) : licensePreview.mime.includes("pdf") ? (
              <iframe src={licensePreview.url} title="Doctor License PDF" style={{ width: "100%", height: "70vh", border: "1px solid var(--line)", borderRadius: 12, background: "#fff" }} />
            ) : (
              <div style={{ textAlign: "center", maxHeight: "72vh", overflow: "auto", background: "rgba(0,0,0,0.28)", borderRadius: 12, padding: 12 }}>
                <img src={licensePreview.url} alt="Doctor License" style={{ maxWidth: "100%", maxHeight: "68vh", borderRadius: 8, objectFit: "contain" }} />
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
