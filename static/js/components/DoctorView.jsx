function DoctorView({token,name,userId,isVerified,updateVerified,logout}){
  useEffect(()=>{ document.body.classList.add("doctor-scope"); return ()=> document.body.classList.remove("doctor-scope"); },[]);
  
  const [lookupId, setLookupId] = useState("");
  const [pastVisit, setPastVisit] = useState(null);
  const [pastOrigUrl, setPastOrigUrl] = useState(null);
  const [pastView, setPastView] = useState("p2_overlay");
  const [pastError, setPastError] = useState(null);
  const [notes, setNotes] = useState("");
  const [confirmed, setConfirmed] = useState(true);
  const [msg, setMsg] = useState(null);
  const [patients, setPatients] = useState([]);
  const [assignedPatients, setAssignedPatients] = useState([]);
  const [unassignedPatients, setUnassignedPatients] = useState([]);
  const [adminContacts, setAdminContacts] = useState([]);
  const [activeTab, setActiveTab] = useState(() => {
    const t = getQueryParam("tab");
    if (t === "queue") return "review";
    return ["review", "patients", "progression", "messages"].includes(t) ? t : "review";
  });
  const [selectedPatientId, setSelectedPatientId] = useState(null);
  const [chatTarget, setChatTarget] = useState(null); // { type: "patient"|"admin", id: ... }
  const [loadingVisitId, setLoadingVisitId] = useState(null);
  const [myUserId, setMyUserId] = useState(userId);
  const [selectedModel, setSelectedModel] = useState("phase2");
  const [queueFilter, setQueueFilter] = useState("all");
  const [claimMsg, setClaimMsg] = useState(null);
  const [modalPatient, setModalPatient] = useState(null);
  const [modalSortDesc, setModalSortDesc] = useState(true);
  const [reviewBtnState, setReviewBtnState] = useState("idle"); // "idle" | "saving" | "saved"
  const reviewTimerRef = React.useRef(null);
  const [unreadTotal, setUnreadTotal] = useState(0);
  const [unreadByPatient, setUnreadByPatient] = useState({});
  const [unreadByAdmin, setUnreadByAdmin] = useState({});
  const [licenseUploading, setLicenseUploading] = useState(false);
  const [licenseUploadMsg, setLicenseUploadMsg] = useState(null);

  const uploadLicenseFile = async(e)=>{
    const file = e.target.files && e.target.files[0];
    if(!file) return;
    setLicenseUploading(true);
    setLicenseUploadMsg(null);
    try{
      const fd = new FormData();
      fd.append("file", file);
      const r = await fetch(API+"/auth/doctor/upload-license", {
        method: "POST",
        headers: { Authorization: "Bearer " + token },
        body: fd,
      });
      const d = await r.json().catch(()=>({}));
      if(!r.ok) throw new Error(d.detail || "Upload failed");
      setLicenseUploadMsg({ ok: true, text: `Uploaded "${file.name}". Admin can now view it.` });
    }catch(err){
      setLicenseUploadMsg({ ok: false, text: err.message });
    }finally{
      setLicenseUploading(false);
      e.target.value = "";
    }
  };

  const loadMsgSummary = useCallback(async()=>{
    try{
      const r = await fetch(API+"/messages/doctor/summary",{headers:{Authorization:"Bearer "+token}});
      if(r.ok){
        const d = await r.json();
        setUnreadTotal(d.unread_count || 0);
        setUnreadByPatient(d.by_patient || {});
        setUnreadByAdmin(d.by_admin || {});
      }
    }catch(_){}
  },[token]);

  useEffect(()=>{
    loadMsgSummary();
    const timer = setInterval(loadMsgSummary, 10000);
    return ()=>clearInterval(timer);
  },[loadMsgSummary]);

  const effectiveChatTarget = chatTarget || (selectedPatientId ? { type: "patient", id: selectedPatientId } : (adminContacts[0] ? { type: "admin", id: adminContacts[0].user_id } : null));

  useEffect(()=>{
    if(activeTab !== "messages" || !effectiveChatTarget) return;
    if(effectiveChatTarget.type === "patient"){
      fetch(API+`/messages/doctor/mark-read/${encodeURIComponent(effectiveChatTarget.id)}`,{
        method:"POST", headers:{Authorization:"Bearer "+token}
      }).then(()=>loadMsgSummary()).catch(()=>{});
    } else if(effectiveChatTarget.type === "admin"){
      fetch(API+`/messages/doctor/mark-read-admin/${effectiveChatTarget.id}`,{
        method:"POST", headers:{Authorization:"Bearer "+token}
      }).then(()=>loadMsgSummary()).catch(()=>{});
    }
  },[activeTab, effectiveChatTarget?.type, effectiveChatTarget?.id, token, loadMsgSummary]);

  useEffect(()=>()=>{ if(reviewTimerRef.current) clearTimeout(reviewTimerRef.current); },[]);

  const fmtDateTime = (iso) => {
    if(!iso) return "—";
    const s = String(iso);
    const d = new Date((s.endsWith("Z") || /[+-]\d{2}:?\d{2}$/.test(s)) ? s : s + "Z");
    return d.toLocaleDateString(undefined, { month:"short", day:"numeric", year:"numeric" }) + " · " +
      d.toLocaleTimeString(undefined, { hour:"numeric", minute:"2-digit" });
  };

  useEffect(()=>{
    if(!modalPatient) return;
    const onKey = (e)=>{ if(e.key === "Escape") setModalPatient(null); };
    window.addEventListener("keydown", onKey);
    return ()=>window.removeEventListener("keydown", onKey);
  },[modalPatient]);

  useEffect(()=>{
    fetch(API+"/auth/me",{headers:{Authorization:"Bearer "+token}})
      .then(r=>r.ok?r.json():null)
      .then(me=>{
        if(me){
          setMyUserId(me.user_id);
          if(updateVerified) updateVerified(me.is_verified, me.user_id);
        }
      }).catch(()=>{});
  },[token]);

  // Keep a lightweight presence + unread notification socket open while the doctor is logged in
  useEffect(()=>{
    if(!token) return;
    const proto = location.protocol==="https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/ws/chat?token=${encodeURIComponent(token)}`);
    ws.onmessage = (e)=>{
      try{
        const d = JSON.parse(e.data);
        if(d.type === "presence") return;
        if(d.id && myUserId && Number(d.sender_id) !== Number(myUserId)){
          const isKnownPat = assignedPatients.some(p=>Number(p.patient_user_id) === Number(d.sender_id));
          if(!isKnownPat){
            fetch(API+"/messages/doctor/admins",{headers:{Authorization:"Bearer "+token}})
              .then(r=>r.ok?r.json():null)
              .then(list=>{ if(list) setAdminContacts(list); })
              .catch(()=>{});
          }
          if(activeTab === "messages" && effectiveChatTarget?.type === "admin" && Number(effectiveChatTarget.id) === Number(d.sender_id)){
            fetch(API+`/messages/doctor/mark-read-admin/${effectiveChatTarget.id}`,{
              method:"POST", headers:{Authorization:"Bearer "+token}
            }).then(()=>loadMsgSummary()).catch(()=>{});
            return;
          }
          if(activeTab === "messages" && effectiveChatTarget?.type === "patient" && selectedPatientId){
            const cur = assignedPatients.find(p=>p.patient_id === selectedPatientId);
            if(cur && Number(cur.patient_user_id) === Number(d.sender_id)){
              fetch(API+`/messages/doctor/mark-read/${encodeURIComponent(selectedPatientId)}`,{
                method:"POST", headers:{Authorization:"Bearer "+token}
              }).then(()=>loadMsgSummary()).catch(()=>{});
              return;
            }
          }
          loadMsgSummary();
        }
      }catch(_){}
    };
    return ()=>ws.close();
  },[token, myUserId, activeTab, selectedPatientId, effectiveChatTarget?.type, effectiveChatTarget?.id, assignedPatients, loadMsgSummary]);

  const loadPatients = useCallback(async()=>{
    const [visitsRes, assignedRes, unassignedRes, adminsRes] = await Promise.all([
      fetch(API+"/visits/doctor/my-patients",{headers:{Authorization:"Bearer "+token}}),
      fetch(API+"/visits/doctor/patients",{headers:{Authorization:"Bearer "+token}}),
      fetch(API+"/visits/doctor/unassigned-patients",{headers:{Authorization:"Bearer "+token}}),
      fetch(API+"/messages/doctor/admins",{headers:{Authorization:"Bearer "+token}})
    ]);
    if(visitsRes.ok) {
      setPatients(await visitsRes.json());
    }
    if(assignedRes.ok) {
      const aData = await assignedRes.json();
      setAssignedPatients(aData);
      if(aData.length > 0 && !selectedPatientId) {
        setSelectedPatientId(aData[0].patient_id);
      }
    }
    if(unassignedRes.ok) {
      setUnassignedPatients(await unassignedRes.json());
    }
    if(adminsRes.ok) {
      setAdminContacts(await adminsRes.json());
    }
  },[token, selectedPatientId]);

  const claimPatient = async(patientId)=>{
    setClaimMsg(null);
    const res = await fetch(API+`/visits/doctor/claim-patient/${patientId}`,{method:"POST",headers:{Authorization:"Bearer "+token}});
    const data = await res.json().catch(()=>({}));
    if(!res.ok){ setClaimMsg(data.detail || "Could not assign patient"); return; }
    setClaimMsg("Patient assigned to your practice.");
    loadPatients();
  };

  useEffect(()=>{ loadPatients(); },[loadPatients]);

  useEffect(()=>{
    let objUrl = null;
    if(!pastVisit?.visit_id){ setPastOrigUrl(null); return; }
    fetch(API+`/visits/${pastVisit.visit_id}/image`,{headers:{Authorization:"Bearer "+token}})
      .then(r=>r.ok?r.blob():null)
      .then(b=>{
        if(b){ objUrl = URL.createObjectURL(b); setPastOrigUrl(objUrl); }
        else setPastOrigUrl(null);
      }).catch(()=>setPastOrigUrl(null));
    return ()=>{ if(objUrl) URL.revokeObjectURL(objUrl); };
  },[pastVisit?.visit_id, token]);

  const openPast = useCallback(async(idOrToken, opts = {})=>{
    const { fromPop = false } = opts;
    if(!idOrToken) return;
    if(reviewTimerRef.current) clearTimeout(reviewTimerRef.current);
    setReviewBtnState("idle");
    setPastError(null); setMsg(null); setPastVisit(null);
    setLoadingVisitId(String(idOrToken));
    try{
      const res = await fetch(API+`/visits/${encodeURIComponent(idOrToken)}`,{headers:{Authorization:"Bearer "+token}});
      const data = await res.json();
      if(!res.ok) throw new Error(data.detail||"Could not load that visit");
      setPastVisit(data);
      setLookupId(data.public_id || String(data.visit_id));
      setNotes(data.doctor_notes||"");
      setConfirmed(data.mask_confirmed !== false);
      if(data.patient_id) setSelectedPatientId(data.patient_id);
      if(data.phase2){ setSelectedModel("phase2"); setPastView("p2_overlay"); }
      else if(data.phase1){ setSelectedModel("phase1"); setPastView("p1_overlay"); }
      setActiveTab("review");
      const tokenStr = data.public_id || String(data.visit_id);
      syncRoute({ tab: "queue", visit: tokenStr }, { replace: fromPop });
      window.scrollTo({ top: 0, behavior: 'smooth' });
    }catch(e){
      setPastError(e.message);
    }finally{
      setLoadingVisitId(null);
    }
  }, [token]);

  const goTab = useCallback((nextTab, opts = {}) => {
    const { replace = false, visit } = opts;
    setActiveTab(nextTab);
    if (nextTab === "review") {
      const vToken = visit !== undefined ? visit : (pastVisit ? (pastVisit.public_id || String(pastVisit.visit_id)) : "");
      syncRoute(vToken ? { tab: "queue", visit: vToken } : { tab: "queue" }, { replace });
    } else {
      syncRoute({ tab: nextTab }, { replace });
    }
  }, [pastVisit]);

  const closePast = useCallback((opts = {}) => {
    const { fromPop = false } = opts;
    setPastVisit(null);
    setLookupId("");
    setMsg(null);
    setActiveTab("review");
    syncRoute({ tab: "queue" }, { replace: fromPop });
  }, []);

  useEffect(() => {
    const qVisit = getQueryParam("visit");
    const qTab = getQueryParam("tab");
    if (qVisit) { openPast(qVisit, { fromPop: true }); return; }
    const hash = window.location.hash;
    if (hash.startsWith('#visit-')) { openPast(hash.replace('#visit-', ''), { fromPop: true }); return; }
    if (!qTab) syncRoute({ tab: activeTab === "review" ? "queue" : activeTab }, { replace: true });
  }, [openPast]);

  useEffect(() => {
    const onPop = () => {
      const qTab = getQueryParam("tab");
      const qVisit = getQueryParam("visit");
      const mappedTab = qTab === "queue" ? "review" : (["patients", "progression", "messages"].includes(qTab) ? qTab : "review");
      if (qVisit) {
        openPast(qVisit, { fromPop: true });
      } else {
        setPastVisit(null);
        setLookupId("");
        setMsg(null);
        setActiveTab(mappedTab);
      }
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, [openPast]);

  const submitReview = async()=>{
    if(!pastVisit || reviewBtnState === "saving") return;
    if(reviewTimerRef.current) clearTimeout(reviewTimerRef.current);
    setPastError(null); setMsg(null); setReviewBtnState("saving");
    try{
      const res = await fetch(API+`/visits/${pastVisit.visit_id}/review`,{
        method:"POST",
        headers:{"Content-Type":"application/json",Authorization:"Bearer "+token},
        body:JSON.stringify({doctor_notes:notes,mask_confirmed:confirmed,review_status:"reviewed"})
      });
      if(!res.ok){
        const err = await res.json().catch(()=>({}));
        throw new Error(err.detail || "Failed to save review");
      }
      const updated = await res.json();
      setPastVisit(updated);
      loadPatients();
      setReviewBtnState("saved");
      reviewTimerRef.current = setTimeout(()=>setReviewBtnState("idle"), 1800);
    }catch(e){
      setPastError(e.message);
      setReviewBtnState("idle");
    }
  };

  const handleModelSwitch = (m) => {
    setSelectedModel(m);
    if(m === "phase2" && pastVisit?.phase2) setPastView("p2_overlay");
    if(m === "phase1" && pastVisit?.phase1) setPastView("p1_overlay");
  };

  const buildTabs = (resData) => {
    const t = [];
    if(pastOrigUrl) t.push(["original", "Original"]);
    const activeM = (selectedModel === "phase2" && resData?.phase2) ? "phase2" : (resData?.phase1 ? "phase1" : (resData?.phase2 ? "phase2" : null));
    if(activeM === "phase1" && resData?.phase1) {
      t.push(["p1_overlay", "Overlay"]); t.push(["p1_boundary", "Boundary"]); t.push(["p1_mask", "Mask"]);
    }
    if(activeM === "phase2" && resData?.phase2) {
      t.push(["p2_overlay", "Overlay"]); t.push(["p2_boundary", "Boundary"]); t.push(["p2_tissue", "Tissue"]); t.push(["p2_mask", "Mask"]);
    }
    return t;
  };

  const getShownImage = (v, resData) => {
    if(!resData) return null;
    if(v==="original") return pastOrigUrl;
    if(v.startsWith("p1_") && resData.phase1?.images) return resData.phase1.images[v.replace("p1_","")];
    if(v.startsWith("p2_") && resData.phase2?.images) return resData.phase2.images[v.replace("p2_","")];
    return resData.phase2?.images?.overlay || resData.phase1?.images?.overlay || null;
  };

  const currentPatientObj = assignedPatients.find(p=>p.patient_id === selectedPatientId) || patients.find(p=>p.patient_id === selectedPatientId);
  const activeAdminObj = effectiveChatTarget?.type === "admin" ? adminContacts.find(a=>Number(a.user_id) === Number(effectiveChatTarget.id)) : null;
  const activeChatUserId = activeAdminObj ? activeAdminObj.user_id : (currentPatientObj ? currentPatientObj.patient_user_id : (pastVisit ? pastVisit.patient_user_id : null));
  const activeChatUrl = activeAdminObj ? `/messages/doctor/admin-thread/${activeAdminObj.user_id}` : (selectedPatientId ? `/messages/doctor/thread/${selectedPatientId}` : (pastVisit ? `/messages/doctor/thread/${pastVisit.patient_id}` : null));
  const activeChatTitle = activeAdminObj ? `Admin · ${activeAdminObj.full_name}` : (currentPatientObj ? currentPatientObj.patient_name : "Select a contact");
  const activeChatReadOnly = !activeAdminObj && Boolean(currentPatientObj && currentPatientObj.is_active_assignment === false);
  const selectedPatientVisits = selectedPatientId ? patients.filter(v=>v.patient_id === selectedPatientId) : patients;

  const pendingCount = patients.filter(v=>v.review_status === "pending").length;
  const filteredStackedPatients = assignedPatients.filter(p => {
    if(queueFilter === "pending") return (p.pending_count || 0) > 0;
    if(queueFilter === "reviewed") return (p.visit_count || 0) > 0 && (p.pending_count || 0) === 0;
    return true;
  });
  const modalVisits = modalPatient
    ? patients
        .filter(v => v.patient_id === modalPatient.patient_id)
        .slice()
        .sort((a, b) => modalSortDesc
          ? new Date(b.created_at) - new Date(a.created_at)
          : new Date(a.created_at) - new Date(b.created_at))
    : [];

  return (
    <div style={{minHeight:"100vh",display:"flex",flexDirection:"column"}}>
      <header className="topnav">
        <div className="topnav-inner">
          <div className="nav-brand" onClick={()=>closePast()}>
            <BrandMark />
            <span className="brand-badge">Clinician</span>
          </div>

          <nav className="nav-links">
            <button className={`nav-link ${activeTab==="review"?"active":""}`} onClick={()=> (activeTab==="review" && pastVisit) ? closePast() : goTab("review")}>
              Queue {pendingCount > 0 && <span className="nav-pill-count">{pendingCount}</span>}
            </button>
            <button className={`nav-link ${activeTab==="patients"?"active":""}`} onClick={()=>goTab("patients")}>
              Patients
            </button>
            <button className={`nav-link ${activeTab==="progression"?"active":""}`} onClick={()=>goTab("progression")}>
              Progression
            </button>
            <button className={`nav-link ${activeTab==="messages"?"active":""}`} onClick={()=>goTab("messages")}>
              Messages {unreadTotal > 0 && <span className="nav-pill-count">{unreadTotal}</span>}
            </button>
          </nav>

          <AccountMenu
            name={`Dr. ${name || "Clinician"}`}
            subtitle={isVerified ? "Verified clinician" : "Pending admin verification"}
            onLogout={logout}
          />
        </div>
      </header>

      <main className="main-area">
        {!isVerified && (
          <div className="warn" style={{marginBottom:20,marginTop:0,display:"flex",justifyContent:"space-between",alignItems:"center",gap:12,flexWrap:"wrap"}}>
            <div>
              <div>Your account is pending admin approval.</div>
              {licenseUploadMsg && (
                <div style={{fontSize:12.5,marginTop:4,color:licenseUploadMsg.ok ? "#30d158" : "#ff8a8a"}}>{licenseUploadMsg.text}</div>
              )}
            </div>
            <div>
              <input id="doc_late_license_file" type="file" accept="image/*,.pdf" hidden onChange={uploadLicenseFile} />
              <button type="button" className="ghost" disabled={licenseUploading} onClick={()=>document.getElementById("doc_late_license_file").click()}>
                {licenseUploading ? "Uploading..." : "Upload / Update License"}
              </button>
            </div>
          </div>
        )}

        {activeTab === "review" && (
          <div>
            {pastVisit ? (
              <div>
                <div className="page-head">
                  <div>
                    <h2 style={{display:"flex",alignItems:"center",flexWrap:"wrap"}}>
                      <span>Case #{pastVisit.public_id || pastVisit.visit_id}</span>
                      <CopyTokenButton text={pastVisit.public_id || String(pastVisit.visit_id)} />
                    </h2>
                    <p>Uploaded {new Date(pastVisit.created_at).toLocaleString()} · Status: {pastVisit.review_status}</p>
                  </div>
                  <div style={{display:"flex",gap:10}}>
                    <button className="ghost" onClick={()=>{if(pastVisit.patient_id){setSelectedPatientId(pastVisit.patient_id); setChatTarget({type:"patient", id:pastVisit.patient_id});} goTab("messages");}}>Message Patient</button>
                    <button className="ghost" onClick={()=>closePast()}>← Back to Queue</button>
                  </div>
                </div>

                {pastVisit.can_edit === false && (
                  <div className="warn" style={{marginBottom:18,marginTop:0}}>
                    Read-only archive: this patient switched to another clinician. You can still view historical scans, notes, and messages, but cannot modify notes or send new messages.
                  </div>
                )}

                <SummaryBento visitData={pastVisit} selectedModel={selectedModel} onSelectModel={handleModelSwitch} />

                <div id="doctor-report-area" className="main-grid reveal-in">
                  <div className="card viewer">
                    {pastVisit.patient_notes && (
                      <div style={{padding:"14px 18px",borderBottom:"1px solid var(--line)",background:"rgba(255,255,255,0.02)"}}>
                        <div className="eyebrow" style={{marginBottom:6}}>Patient reported</div>
                        <div style={{fontSize:13.5,color:"var(--ink)"}}>{pastVisit.patient_notes}</div>
                      </div>
                    )}
                    {pastVisit.image_quality && !pastVisit.image_quality.ok && pastVisit.image_quality.warnings?.length > 0 && (
                      <div style={{padding:"12px 18px",borderBottom:"1px solid var(--line)"}}>
                        <div className="warn" style={{marginTop:0}}>
                          Image quality notice: {pastVisit.image_quality.warnings.join(" · ")}
                        </div>
                      </div>
                    )}
                    <div className="tabs">
                      {buildTabs(pastVisit).map(([id,label])=><button key={id} className="tab" aria-selected={pastView===id} onClick={()=>setPastView(id)}>{label}</button>)}
                    </div>
                    <div className="canvas">
                      <img src={getShownImage(pastView, pastVisit)} alt={pastView}/>
                    </div>
                    <div style={{padding:"18px 20px", borderTop:"1px solid var(--line)"}}>
                      <div className="eyebrow">Clinician Review</div>
                      <textarea id="doctor_review_notes" name="doctor_review_notes" placeholder="Enter clinical observations and treatment plan..." value={notes} onChange={e=>setNotes(e.target.value)} style={{minHeight:84}} disabled={pastVisit.can_edit === false}/>
                      <label className="check"><input id="doctor_mask_confirmed" name="mask_confirmed" type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)} disabled={pastVisit.can_edit === false}/> AI segmentation mask looks accurate</label>
                      <button
                        className={`primary ${reviewBtnState==="saved" ? "btn-saved" : ""}`}
                        style={{width:"100%",display:"inline-flex",alignItems:"center",justifyContent:"center",gap:8}}
                        onClick={submitReview}
                        disabled={pastVisit.can_edit === false || reviewBtnState === "saving"}
                      >
                        {pastVisit.can_edit === false ? (
                          "Read-Only (Patient Reassigned)"
                        ) : reviewBtnState === "saving" ? (
                          <>
                            <span className="spin" style={{width:14,height:14,border:"2px solid rgba(0,0,0,0.25)",borderTopColor:"#000",borderRadius:"50%"}}/>
                            <span>Saving Review...</span>
                          </>
                        ) : reviewBtnState === "saved" ? (
                          <>
                            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.8" strokeLinecap="round" strokeLinejoin="round">
                              <path d="M20 6L9 17l-5-5"/>
                            </svg>
                            <span>Review Saved</span>
                          </>
                        ) : (
                          pastVisit.review_status === "reviewed" ? "Edit Review" : "Save Clinical Review"
                        )}
                      </button>
                      {pastError && <div className="err" style={{marginTop:10,marginBottom:0}}>{pastError}</div>}
                    </div>
                  </div>
                  <div>
                    <DynamicReadout visitData={pastVisit} selectedModel={selectedModel} />
                  </div>
                </div>
              </div>
            ) : (
              <div>
                <div className="page-head">
                  <div>
                    <h2>Clinical Review Queue</h2>
                    <p>Review incoming patient scans or jump directly to a case by its token.</p>
                  </div>
                  <button className="ghost" onClick={loadPatients}>Refresh</button>
                </div>

                <div className="bento-3">
                  <div className="bento-card"><div className="eyebrow">Assigned Patients</div><div style={{fontSize:30,fontWeight:700}} className="mono">{assignedPatients.length}</div></div>
                  <div className="bento-card"><div className="eyebrow">Total Scans</div><div style={{fontSize:30,fontWeight:700}} className="mono">{patients.length}</div></div>
                  <div className="bento-card"><div className="eyebrow">Pending Review</div><div style={{fontSize:30,fontWeight:700,color:"var(--teal)"}} className="mono">{pendingCount}</div></div>
                </div>

                <div className="card" style={{padding:20,marginBottom:18}}>
                  <div className="eyebrow">Open case by token</div>
                  <div style={{display:"flex",gap:10}}>
                    <input id="doctor_lookup_id" name="lookup_id" placeholder="Enter 8-character visit token (e.g. a3f9c012)" value={lookupId} onChange={e=>setLookupId(e.target.value)} style={{marginBottom:0}}/>
                    <button className="primary" onClick={()=>openPast(lookupId)}>Open Case</button>
                  </div>
                  {pastError && <div className="err" style={{marginTop:12,marginBottom:0}}>{pastError}</div>}
                </div>

                <div className="card" style={{padding:20}}>
                  <div style={{display:"flex",justifyContent:"space-between",alignItems:"center",marginBottom:14,flexWrap:"wrap",gap:10}}>
                    <div>
                      <div className="eyebrow" style={{marginBottom:2}}>Patient Queue (Newest Activity First)</div>
                      <div style={{fontSize:12,color:"var(--ink-dim)"}}>Click any patient name to view all their visits, dates &amp; times.</div>
                    </div>
                    <div className="seg-toggle">
                      {["all","pending","reviewed"].map(f=>(
                        <button key={f} type="button" className="seg-btn" aria-selected={queueFilter===f} onClick={()=>setQueueFilter(f)} style={{textTransform:"capitalize",padding:"6px 14px"}}>{f}</button>
                      ))}
                    </div>
                  </div>
                  {filteredStackedPatients.length===0 && <p style={{color:"var(--ink-faint)",fontSize:13.5,margin:0}}>No patients in this view.</p>}
                  {filteredStackedPatients.map(p=>{
                    const lv = p.latest_visit;
                    return (
                      <div key={p.patient_id} className="hist-item" style={{gridTemplateColumns:"135px 1.2fr 1.1fr 120px auto",cursor:"pointer"}} onClick={()=>setModalPatient(p)}>
                        <span className="mono">
                          #{p.patient_id}
                          {p.is_active_assignment === false && <span style={{display:"block",fontSize:10,color:"#ffb340"}}>Former · Read-Only</span>}
                        </span>
                        <div>
                          <button type="button" className="pat-link" onClick={(e)=>{e.stopPropagation(); setModalPatient(p);}}>
                            {p.patient_name}
                          </button>
                          <div style={{fontSize:11.5,color:"var(--ink-dim)",marginTop:3}}>
                            {p.visit_count} {p.visit_count===1?"visit":"visits"}
                            {p.pending_count > 0 && <span style={{color:"var(--teal)",fontWeight:600}}> · {p.pending_count} pending</span>}
                          </div>
                        </div>
                        <div style={{fontSize:12.5,color:"var(--ink-dim)"}} className="mono">
                          <div>{fmtDateTime(p.latest_visit_at || p.assigned_at)}</div>
                          <div style={{fontSize:10.5,color:"var(--ink-faint)",marginTop:2}}>{p.latest_visit_at ? "Latest visit" : "Joined / Assigned"}</div>
                        </div>
                        <div>
                          {lv ? (
                            <>
                              <div className="mono" style={{fontSize:12.5}}>{lv.coverage_pct?.toFixed(2)}%</div>
                              <div className="mono" style={{fontSize:11,color:"var(--ink-dim)"}}>{stripEmoji(lv.severity_label) || "UNKNOWN"}</div>
                            </>
                          ) : (
                            <span style={{fontSize:12,color:"var(--ink-faint)"}}>No scans yet</span>
                          )}
                        </div>
                        <div style={{display:"flex",gap:8,alignItems:"center"}} onClick={e=>e.stopPropagation()}>
                          {lv && (
                            <button type="button" className="ghost" style={{padding:"7px 12px",fontSize:12}} onClick={()=>openPast(lv.public_id || String(lv.visit_id))}>
                              Open Latest
                            </button>
                          )}
                          <button type="button" className="primary" style={{padding:"7px 14px",fontSize:12}} onClick={()=>setModalPatient(p)}>
                            Visits ({p.visit_count})
                          </button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        )}

        {activeTab === "patients" && (
          <div>
            <div className="page-head">
              <div>
                <h2>Patients Directory</h2>
                <p>Active patients, historical read-only archives, and unassigned patients you can add.</p>
              </div>
              <button className="ghost" onClick={loadPatients}>Refresh</button>
            </div>
            {claimMsg && <div className="banner-cta" style={{marginBottom:16}}><span style={{fontSize:13.5,fontWeight:600}}>{claimMsg}</span></div>}
            <div className="card" style={{padding:20,marginBottom:20}}>
              <div className="eyebrow">Your Patients ({assignedPatients.length})</div>
              {assignedPatients.length===0 && <p style={{color:"var(--ink-faint)",fontSize:13.5,margin:0}}>No patients yet.</p>}
              {assignedPatients.map(p=>(
                <div key={p.patient_id} className="hist-item" style={{gridTemplateColumns:"130px 1fr 1.1fr 1fr auto auto"}}>
                  <span className="mono">#{p.patient_id}</span>
                  <div>
                    <button type="button" className="pat-link" onClick={()=>setModalPatient(p)}>{p.patient_name}</button>
                    {p.is_active_assignment === false && <span style={{display:"inline-block",marginLeft:8,fontSize:10.5,padding:"2px 8px",borderRadius:99,background:"rgba(255,159,10,0.16)",color:"#ffb340"}}>Former · Read-Only</span>}
                  </div>
                  <span style={{color:"var(--ink-dim)",fontSize:12.5}} className="mono">{fmtDateTime(p.latest_visit_at || p.assigned_at)}</span>
                  <span style={{color:"var(--ink-dim)",fontSize:13}}>{p.email}</span>
                  <span className="mono" style={{fontSize:12.5}}>{p.visit_count} {p.visit_count===1?"scan":"scans"}</span>
                  <button className="ghost" onClick={()=>{setSelectedPatientId(p.patient_id); setChatTarget({type:"patient", id:p.patient_id}); goTab("messages");}}>
                    {p.is_active_assignment === false ? "View Chat" : "Message"}
                  </button>
                </div>
              ))}
            </div>

            {isVerified && (
              <div className="card" style={{padding:20}}>
                <div className="eyebrow">Unassigned Patients ({unassignedPatients.length})</div>
                {unassignedPatients.length===0 && <p style={{color:"var(--ink-faint)",fontSize:13.5,margin:0}}>All registered patients currently have a clinician assigned.</p>}
                {unassignedPatients.map(p=>(
                  <div key={p.patient_id} className="hist-item" style={{gridTemplateColumns:"130px 1fr 1fr auto auto"}}>
                    <span className="mono">#{p.patient_id}</span>
                    <span style={{fontWeight:600}}>{p.patient_name}</span>
                    <span style={{color:"var(--ink-dim)",fontSize:13}}>{p.email}</span>
                    <span className="mono" style={{fontSize:12.5}}>{p.visit_count} {p.visit_count===1?"scan":"scans"}</span>
                    <button className="primary" style={{padding:"8px 16px"}} onClick={()=>claimPatient(p.patient_id)}>Assign to Me</button>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        <div style={{display: activeTab === "progression" ? "block" : "none"}}>
          <div className="page-head">
            <div>
              <h2>Progression Studio</h2>
              <p>Analyze 30-day wound simulations or compare two visits for a selected patient.</p>
            </div>
          </div>
          <div className="card" style={{padding:18,marginBottom:16}}>
            <label htmlFor="prog_patient_select" className="eyebrow">Patient</label>
            <select id="prog_patient_select" value={selectedPatientId||""} onChange={e=>setSelectedPatientId(e.target.value)} style={{marginBottom:0}}>
              {assignedPatients.map(p=>(
                <option key={p.patient_id} value={p.patient_id}>Patient #{p.patient_id} — {p.patient_name} ({p.visit_count} {p.visit_count===1?"scan":"scans"})</option>
              ))}
            </select>
          </div>
          <ProgressionPanel token={token} history={selectedPatientVisits} />
        </div>

        {activeTab === "messages" && (
          <div>
            <div className="page-head">
              <div>
                <h2>Messages</h2>
                <p>Direct real-time consultation with your assigned patients.</p>
              </div>
            </div>
            <div className="split-chat">
              <div className="card chat-roster">
                {adminContacts.length > 0 && (
                  <div style={{marginBottom:10}}>
                    <div className="eyebrow" style={{padding:"4px 6px 0"}}>Admin Verification</div>
                    {adminContacts.map(a=>{
                      const aCount = unreadByAdmin[String(a.user_id)] || 0;
                      const isSel = effectiveChatTarget?.type === "admin" && Number(effectiveChatTarget.id) === Number(a.user_id);
                      return (
                        <button
                          key={`adm-${a.user_id}`}
                          className={`roster-item ${isSel?"active":""}`}
                          style={{marginBottom:6}}
                          onClick={()=>setChatTarget({type:"admin", id:a.user_id})}
                        >
                          <div style={{display:"flex",justifyContent:"space-between",alignItems:"center",gap:8}}>
                            <span style={{fontWeight:600,fontSize:13.5}}>{a.full_name}</span>
                            {aCount > 0 && <span className="nav-pill-count">{aCount}</span>}
                          </div>
                          <div style={{fontSize:11.5,color:"var(--teal)",marginTop:3}}>Admin Support</div>
                        </button>
                      );
                    })}
                  </div>
                )}

                <div className="eyebrow" style={{padding:"4px 6px 0"}}>Patients ({assignedPatients.length})</div>
                {assignedPatients.length===0 && <p style={{color:"var(--ink-faint)",fontSize:13,margin:6}}>No patients assigned yet.</p>}
                {assignedPatients.map(p=>{
                  const uCount = unreadByPatient[p.patient_id] || 0;
                  const isSel = effectiveChatTarget?.type === "patient" && selectedPatientId === p.patient_id;
                  return (
                    <button
                      key={p.patient_id}
                      className={`roster-item ${isSel?"active":""}`}
                      onClick={()=>{setSelectedPatientId(p.patient_id); setChatTarget({type:"patient", id:p.patient_id});}}
                    >
                      <div style={{display:"flex",justifyContent:"space-between",alignItems:"center",gap:8}}>
                        <span style={{fontWeight:600,fontSize:13.5}}>{p.patient_name}</span>
                        {uCount > 0 && <span className="nav-pill-count">{uCount}</span>}
                      </div>
                      <div style={{fontSize:11.5,color:"var(--ink-dim)",marginTop:3}}>
                        {p.visit_count} {p.visit_count===1?"scan":"scans"}
                        {p.is_active_assignment === false ? " · Read-Only" : ""}
                      </div>
                    </button>
                  );
                })}
              </div>
              <ChatPanel
                fetchUrl={activeChatUrl}
                token={token}
                myUserLabel={name}
                myUserId={myUserId}
                otherUserId={activeChatUserId}
                title={activeChatTitle}
                readOnly={activeChatReadOnly}
                readOnlyReason="Patient reassigned to another clinician — chat history is read-only."
                height={540}
              />
            </div>
          </div>
        )}

        {modalPatient && (
          <div className="modal-backdrop" onClick={()=>setModalPatient(null)}>
            <div className="modal-box" onClick={e=>e.stopPropagation()}>
              <div style={{display:"flex",justifyContent:"space-between",alignItems:"flex-start",gap:14,marginBottom:18,flexWrap:"wrap"}}>
                <div>
                  <div style={{display:"flex",alignItems:"center",gap:8,flexWrap:"wrap"}}>
                    <h3 style={{margin:0,fontSize:22,fontWeight:800}}>{modalPatient.patient_name}</h3>
                    {modalPatient.is_active_assignment === false && (
                      <span style={{fontSize:11,padding:"3px 9px",borderRadius:99,background:"rgba(255,159,10,0.16)",color:"#ffb340",fontWeight:600}}>Former · Read-Only</span>
                    )}
                  </div>
                  <div style={{display:"flex",alignItems:"center",gap:8,marginTop:6,flexWrap:"wrap"}}>
                    <span className="mono" style={{fontSize:13,color:"var(--teal)",fontWeight:600}}>#{modalPatient.patient_id}</span>
                    <CopyTokenButton text={modalPatient.patient_id} />
                    <span style={{fontSize:12.5,color:"var(--ink-dim)"}}>· {modalPatient.email}</span>
                  </div>
                </div>
                <div style={{display:"flex",gap:8}}>
                  <button type="button" className="ghost" onClick={()=>{setSelectedPatientId(modalPatient.patient_id); setChatTarget({type:"patient", id:modalPatient.patient_id}); setModalPatient(null); goTab("messages");}}>
                    {modalPatient.is_active_assignment === false ? "View Chat" : "Message"}
                  </button>
                  <button type="button" className="ghost" onClick={()=>setModalPatient(null)}>✕</button>
                </div>
              </div>

              <div className="bento-3" style={{marginBottom:18}}>
                <div className="bento-card" style={{padding:"14px 16px"}}>
                  <div className="eyebrow" style={{marginBottom:4}}>Total Visits</div>
                  <div className="mono" style={{fontSize:22,fontWeight:700}}>{modalVisits.length}</div>
                </div>
                <div className="bento-card" style={{padding:"14px 16px"}}>
                  <div className="eyebrow" style={{marginBottom:4}}>Pending Review</div>
                  <div className="mono" style={{fontSize:22,fontWeight:700,color:"var(--teal)"}}>{modalPatient.pending_count || 0}</div>
                </div>
                <div className="bento-card" style={{padding:"14px 16px"}}>
                  <div className="eyebrow" style={{marginBottom:4}}>Latest Activity</div>
                  <div className="mono" style={{fontSize:12.5,fontWeight:600}}>{fmtDateTime(modalPatient.latest_visit_at || modalPatient.assigned_at)}</div>
                </div>
              </div>

              <div style={{display:"flex",justifyContent:"space-between",alignItems:"center",marginBottom:12}}>
                <div className="eyebrow" style={{marginBottom:0}}>Visit History ({modalVisits.length})</div>
                <div className="seg-toggle">
                  <button type="button" className="seg-btn" style={{padding:"5px 12px",fontSize:11.5}} aria-selected={modalSortDesc} onClick={()=>setModalSortDesc(true)}>Newest First</button>
                  <button type="button" className="seg-btn" style={{padding:"5px 12px",fontSize:11.5}} aria-selected={!modalSortDesc} onClick={()=>setModalSortDesc(false)}>Oldest First</button>
                </div>
              </div>

              {modalVisits.length === 0 ? (
                <p style={{color:"var(--ink-faint)",fontSize:13.5,margin:"12px 0"}}>This patient hasn't uploaded any wound scans yet.</p>
              ) : (
                modalVisits.map(v=>{
                  const ref = v.public_id || String(v.visit_id);
                  return (
                    <div key={v.visit_id} className="hist-item" style={{gridTemplateColumns:"105px 1.2fr 85px 110px auto",cursor:"pointer"}} onClick={()=>{setModalPatient(null); openPast(ref);}}>
                      <span className="mono" style={{fontWeight:600}}>#{ref}</span>
                      <span className="mono" style={{fontSize:12.5,color:"var(--ink-dim)"}}>{fmtDateTime(v.created_at)}</span>
                      <span className="mono">{v.coverage_pct?.toFixed(2)}%</span>
                      <div>
                        <div className="mono" style={{fontSize:12}}>{stripEmoji(v.severity_label) || "UNKNOWN"}</div>
                        {v.wagner_grade != null && <div style={{fontSize:10.5,color:"var(--ink-dim)"}}>Wagner G{v.wagner_grade}</div>}
                      </div>
                      <span className={`status ${v.review_status}`}>{v.review_status}</span>
                    </div>
                  );
                })
              )}
            </div>
          </div>
        )}

        <p className="disclaimer">For educational and clinical research support only. Not a standalone medical diagnosis.</p>
      </main>
    </div>
  );
}
