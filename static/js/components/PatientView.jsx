function PatientView({token,name,userId,updateVerified,logout}){
  const [preview,setPreview] = useState(null);
  const [pendingFile,setPendingFile] = useState(null);
  const [patientNote,setPatientNote] = useState("");
  const [phases, setPhases] = useState({p1:true, p2:true});
  const [result,setResult] = useState(null);
  const [history,setHistory] = useState([]);
  const [loading,setLoading] = useState(false);
  const [error,setError] = useState(null);
  const [view,setView] = useState("original");
  const [historyLoading,setHistoryLoading] = useState(false);
  const [activeTab, setActiveTab] = useState(() => {
    const t = getQueryParam("tab");
    return ["scan", "history", "progression", "messages", "doctor"].includes(t) ? t : "scan";
  });
  const [loadingVisitId, setLoadingVisitId] = useState(null);
  const [myUserId, setMyUserId] = useState(userId);
  const [pastOrigUrl, setPastOrigUrl] = useState(null);
  const [selectedModel, setSelectedModel] = useState("phase2");
  const [unreadMsgs, setUnreadMsgs] = useState(0);
  const [dragOver, setDragOver] = useState(false);

  const loadMsgSummary = useCallback(async()=>{
    try{
      const r = await fetch(API+"/messages/patient/summary",{headers:{Authorization:"Bearer "+token}});
      if(r.ok){
        const d = await r.json();
        setUnreadMsgs(d.unread_count || 0);
      }
    }catch(_){}
  },[token]);

  useEffect(()=>{
    loadMsgSummary();
    const timer = setInterval(loadMsgSummary, 10000);
    return ()=>clearInterval(timer);
  },[loadMsgSummary]);

  useEffect(()=>{
    if(activeTab !== "messages") return;
    fetch(API+"/messages/patient/mark-read",{method:"POST",headers:{Authorization:"Bearer "+token}})
      .then(()=>setUnreadMsgs(0))
      .catch(()=>{});
  },[activeTab, token]);

  useEffect(()=>{
    if(!token || !myUserId) return;
    const proto = location.protocol==="https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/ws/chat?token=${encodeURIComponent(token)}`);
    ws.onmessage = (e)=>{
      try{
        const m = JSON.parse(e.data);
        if(m.type === "presence" || !m.id) return;
        if(Number(m.sender_id) !== Number(myUserId)){
          if(activeTab === "messages"){
            fetch(API+"/messages/patient/mark-read",{method:"POST",headers:{Authorization:"Bearer "+token}}).catch(()=>{});
          } else {
            setUnreadMsgs(c=>c+1);
          }
        }
      }catch(_){}
    };
    return ()=>ws.close();
  },[token, myUserId, activeTab]);

  useEffect(()=>{
    fetch(API+"/auth/me",{headers:{Authorization:"Bearer "+token}})
      .then(r=>r.ok?r.json():null)
      .then(me=>{ if(me){ setMyUserId(me.user_id); if(updateVerified) updateVerified(true, me.user_id); } })
      .catch(()=>{});
  },[token]);

  const loadHistory = useCallback(async()=>{
    setHistoryLoading(true);
    try{
      const res = await fetch(API+"/visits/history",{headers:{Authorization:"Bearer "+token}});
      if(res.ok) setHistory(await res.json());
    } finally { setHistoryLoading(false); }
  },[token]);

  useEffect(()=>{ loadHistory(); },[loadHistory]);

  const pickFile = (file)=>{
    setResult(null); setError(null); setPendingFile(file);
    setPreview(URL.createObjectURL(file));
    setView("original");
  };

  const submitUpload = async()=>{
    if(!pendingFile) return;
    setError(null); setLoading(true);
    try{
      const fd = new FormData(); fd.append("file",pendingFile); fd.append("notes",patientNote);
      const phaseList = [];
      if(phases.p1) phaseList.push("phase1");
      if(phases.p2) phaseList.push("phase2");
      fd.append("phases", phaseList.join(","));
      const res = await fetch(API+"/visits/upload",{method:"POST",headers:{Authorization:"Bearer "+token},body:fd});
      const data = await res.json();
      if(!res.ok) throw new Error(data.detail || "Upload failed");
      setResult(data); setPendingFile(null); setPatientNote("");
      if(data.phase2){ setSelectedModel("phase2"); setView("p2_overlay"); }
      else if(data.phase1){ setSelectedModel("phase1"); setView("p1_overlay"); }
      loadHistory();
    }catch(e){ setError(e.message); }
    finally{ setLoading(false); }
  };

  const [doctorInfo,setDoctorInfo] = useState(null);
  const [doctorList,setDoctorList] = useState([]);
  const [changingDoctor,setChangingDoctor] = useState(false);
  const [newDoctorId,setNewDoctorId] = useState("");
  const [doctorMsg,setDoctorMsg] = useState(null);

  const loadDoctorInfo = useCallback(async()=>{
    const res = await fetch(API+"/messages/patient/contact",{headers:{Authorization:"Bearer "+token}});
    if(res.ok) setDoctorInfo(await res.json());
  },[token]);

  useEffect(()=>{ loadDoctorInfo(); },[loadDoctorInfo]);

  const loadDoctorOptions = useCallback(()=>{
    fetch(API+"/auth/doctors").then(r=>r.json()).then(setDoctorList).catch(()=>setDoctorList([]));
  },[]);

  useEffect(()=>{
    if(activeTab==="doctor" || changingDoctor) loadDoctorOptions();
  },[activeTab, changingDoctor, loadDoctorOptions]);

  const saveDoctorChange = async()=>{
    if(!newDoctorId) return;
    setDoctorMsg(null);
    const res = await fetch(API+"/auth/patient/change-doctor",{method:"POST", headers:{"Content-Type":"application/json",Authorization:"Bearer "+token}, body:JSON.stringify({doctor_id:newDoctorId})});
    const data = await res.json();
    if(!res.ok){ setDoctorMsg(data.detail||"Failed"); return; }
    setDoctorMsg("Doctor updated."); setChangingDoctor(false); setNewDoctorId(""); loadDoctorInfo();
  };

  const doctorUserId = doctorInfo?.assigned ? doctorInfo.user_id : null;
  const [pastVisit,setPastVisit] = useState(null);
  const [pastView,setPastView] = useState("original");
  const [pastError,setPastError] = useState(null);

  const openPast = useCallback(async(idOrToken, opts = {})=>{
    const { fromPop = false } = opts;
    setPastError(null); setPastVisit(null); setPastView("original");
    setLoadingVisitId(String(idOrToken));
    try{
      const res = await fetch(API+`/visits/${encodeURIComponent(idOrToken)}`,{headers:{Authorization:"Bearer "+token}});
      const data = await res.json();
      if(!res.ok) throw new Error(data.detail||"Could not load that visit");
      setPastVisit(data);
      if(data.phase2){ setSelectedModel("phase2"); setPastView("p2_overlay"); }
      else if(data.phase1){ setSelectedModel("phase1"); setPastView("p1_overlay"); }
      setActiveTab("scan");
      const tokenStr = data.public_id || String(data.visit_id);
      syncRoute({ tab: "scan", visit: tokenStr }, { replace: fromPop });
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
    if (nextTab === "scan") {
      const vToken = visit !== undefined ? visit : (pastVisit ? (pastVisit.public_id || String(pastVisit.visit_id)) : "");
      syncRoute(vToken ? { tab: "scan", visit: vToken } : { tab: "scan" }, { replace });
    } else {
      syncRoute({ tab: nextTab }, { replace });
    }
  }, [pastVisit]);

  useEffect(() => {
    const qVisit = getQueryParam("visit");
    const qTab = getQueryParam("tab");
    if (qVisit) { openPast(qVisit, { fromPop: true }); return; }
    const hash = window.location.hash;
    if (hash.startsWith('#visit-')) { openPast(hash.replace('#visit-', ''), { fromPop: true }); return; }
    if (!qTab) syncRoute({ tab: activeTab }, { replace: true });
  }, [openPast]);

  useEffect(() => {
    const onPop = () => {
      const qTab = getQueryParam("tab");
      const qVisit = getQueryParam("visit");
      const validTab = ["scan", "history", "progression", "messages", "doctor"].includes(qTab) ? qTab : "scan";
      if (qVisit) {
        openPast(qVisit, { fromPop: true });
      } else {
        setPastVisit(null);
        setActiveTab(validTab);
      }
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, [openPast]);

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

  const currentResult = pastVisit || result;
  const currentPreview = pastVisit ? pastOrigUrl : preview;
  const activeView = pastVisit ? pastView : view;
  const setActiveView = pastVisit ? setPastView : setView;

  const handleModelSwitch = (m) => {
    setSelectedModel(m);
    if(m === "phase2" && currentResult?.phase2) setActiveView("p2_overlay");
    if(m === "phase1" && currentResult?.phase1) setActiveView("p1_overlay");
  };

  const buildTabs = (resData) => {
    const t = [];
    if(!pastVisit || pastOrigUrl) t.push(["original", "Original"]);
    const activeM = (selectedModel === "phase2" && resData?.phase2) ? "phase2" : (resData?.phase1 ? "phase1" : (resData?.phase2 ? "phase2" : null));
    if(activeM === "phase1" && resData?.phase1) {
      t.push(["p1_overlay", "Overlay"]); t.push(["p1_boundary", "Boundary"]); t.push(["p1_mask", "Mask"]);
    }
    if(activeM === "phase2" && resData?.phase2) {
      t.push(["p2_overlay", "Overlay"]); t.push(["p2_boundary", "Boundary"]); t.push(["p2_tissue", "Tissue"]); t.push(["p2_mask", "Mask"]);
    }
    return t;
  };

  const getShownImage = (v, resData, prev) => {
    if(v==="original") return prev;
    if(resData && v.startsWith("p1_")) return resData.phase1?.images?.[v.replace("p1_","")];
    if(resData && v.startsWith("p2_")) return resData.phase2?.images?.[v.replace("p2_","")];
    return prev;
  };

  const activeTabs = buildTabs(currentResult);
  const shown = getShownImage(activeView, currentResult, currentPreview);

  return (
    <div style={{minHeight:"100vh",display:"flex",flexDirection:"column"}}>
      <header className="topnav">
        <div className="topnav-inner">
          <div className="nav-brand" onClick={()=>{setPastVisit(null); goTab("scan", { visit: "" });}}>
            <BrandMark />
            <span className="brand-badge">Patient</span>
          </div>

          <nav className="nav-links">
            <button className={`nav-link ${activeTab==="scan"?"active":""}`} onClick={()=>goTab("scan")}>Scan</button>
            <button className={`nav-link ${activeTab==="history"?"active":""}`} onClick={()=>goTab("history")}>
              History {history.length > 0 && <span className="nav-pill-count">{history.length}</span>}
            </button>
            <button className={`nav-link ${activeTab==="progression"?"active":""}`} onClick={()=>goTab("progression")}>Progression</button>
            <button className={`nav-link ${activeTab==="messages"?"active":""}`} onClick={()=>goTab("messages")}>
              Messages {unreadMsgs > 0 && <span className="nav-pill-count">{unreadMsgs}</span>}
            </button>
            <button className={`nav-link ${activeTab==="doctor"?"active":""}`} onClick={()=>goTab("doctor")}>Care Team</button>
          </nav>

          <AccountMenu
            name={name}
            subtitle={doctorInfo?.assigned ? `Assigned: Dr. ${doctorInfo.full_name}` : "No doctor selected"}
            onCareTeam={()=>goTab("doctor")}
            careTeamLabel="Care Team & Doctor"
            onLogout={logout}
          />
        </div>
      </header>

      <main className="main-area">
        {doctorInfo && !doctorInfo.assigned && activeTab !== "doctor" && (
          <div className="banner-cta">
            <div>
              <div style={{fontWeight:600,fontSize:14.5}}>Choose your clinician</div>
              <div style={{fontSize:13,color:"var(--ink-dim)",marginTop:2}}>Select a verified doctor so they can review your wound scans and message you directly.</div>
            </div>
            <button className="primary" onClick={()=>goTab("doctor")}>Select Doctor</button>
          </div>
        )}

        {activeTab === "scan" && (
          <div>
            <div className="page-head">
              <div>
                <h2 style={{display:"flex",alignItems:"center",flexWrap:"wrap"}}>
                  <span>{currentResult ? `Visit #${currentResult.public_id || currentResult.visit_id}` : "Wound Intelligence"}</span>
                  {currentResult && <CopyTokenButton text={currentResult.public_id || String(currentResult.visit_id)} />}
                </h2>
                <p>{currentResult ? `Captured ${new Date(currentResult.created_at).toLocaleString()} · Review status: ${currentResult.review_status}` : "Upload a photograph to run dual-engine ulcer segmentation and clinical grading."}</p>
              </div>
              {currentResult && (
                <button className="ghost" onClick={()=>{setPastVisit(null); setResult(null); setPendingFile(null); setPreview(null); goTab("scan", { visit: "" });}}>
                  + New Scan
                </button>
              )}
            </div>

            {pastError && <div className="err">{pastError}</div>}

            {currentResult && (
              <SummaryBento visitData={currentResult} selectedModel={selectedModel} onSelectModel={handleModelSwitch} />
            )}

            <div className="main-grid">
              <div className="card viewer">
                {currentResult?.image_quality && !currentResult.image_quality.ok && currentResult.image_quality.warnings?.length > 0 && (
                  <div style={{padding:"12px 18px",borderBottom:"1px solid var(--line)"}}>
                    <div className="warn" style={{marginTop:0}}>
                      Image quality notice: {currentResult.image_quality.warnings.join(" · ")}
                    </div>
                  </div>
                )}
                <div className="tabs">
                  {activeTabs.map(([id,label])=>(
                    <button key={id} className="tab" aria-selected={activeView===id} disabled={!currentPreview && !currentResult} onClick={()=>setActiveView(id)}>{label}</button>
                  ))}
                </div>
                <div className="canvas">
                  {!currentPreview && !currentResult && (
                    <div
                      className={`drop ${dragOver ? "dragover" : ""}`}
                      onClick={()=>document.getElementById("patient_file_input").click()}
                      onDragOver={e=>{e.preventDefault(); setDragOver(true);}}
                      onDragLeave={()=>setDragOver(false)}
                      onDrop={e=>{
                        e.preventDefault(); setDragOver(false);
                        const f = e.dataTransfer?.files?.[0];
                        if(f) pickFile(f);
                      }}
                    >
                      <div className="drop-icon">
                        <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.3" strokeLinecap="round" strokeLinejoin="round">
                          <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/>
                        </svg>
                      </div>
                      <h3>Drop wound photo here</h3>
                      <p>JPG, PNG or WEBP · Up to 15 MB</p>
                      <span className="ghost" style={{padding:"7px 16px",fontSize:12.5}}>Browse Photo</span>
                      <input id="patient_file_input" name="wound_image" type="file" accept="image/*" hidden onChange={e=>e.target.files[0] && pickFile(e.target.files[0])}/>
                    </div>
                  )}
                  {shown && <img src={shown} alt={activeView}/>}
                </div>

                {currentPreview && !currentResult && !loading && (
                  <div style={{padding:"18px 20px",borderTop:"1px solid var(--line)"}}>
                    <div style={{display:'flex', gap:20, marginBottom:12, flexWrap:'wrap'}}>
                       <label className="check"><input id="check_p2" name="phase_p2" type="checkbox" checked={phases.p2} onChange={e=>setPhases({...phases,p2:e.target.checked})}/> ML Pipeline (Phase 2)</label>
                       <label className="check"><input id="check_p1" name="phase_p1" type="checkbox" checked={phases.p1} onChange={e=>setPhases({...phases,p1:e.target.checked})}/> Heuristic-based (Phase 1)</label>
                    </div>
                    <div className="eyebrow">Symptoms or notes for your doctor (optional)</div>
                    <textarea id="patient_note_input" name="patient_note" placeholder="e.g. slight pain near the outer edge, started 3 days ago..." value={patientNote} onChange={e=>setPatientNote(e.target.value)} style={{minHeight:68,marginBottom:14}}/>
                    <div style={{display:'flex', gap:10}}>
                      <button className="primary" onClick={submitUpload} disabled={!phases.p1 && !phases.p2}>Run AI Analysis</button>
                      <button className="ghost" onClick={()=>{setPreview(null);setResult(null);setPendingFile(null);setPatientNote("");}}>Cancel</button>
                    </div>
                  </div>
                )}

                {loading && <div style={{padding:"18px 20px"}}><span className="mono" style={{color:"var(--teal)",fontSize:12.5}}>ANALYZING WOUND IMAGE...</span></div>}
                {error && <div style={{padding:"16px 20px"}}><div className="err" style={{marginBottom:0}}>{error}</div></div>}

                {currentResult?.doctor_notes && (
                  <div style={{padding:"16px 20px",borderTop:"1px solid var(--line)",background:"rgba(255,255,255,0.02)"}}>
                    <div className="eyebrow" style={{marginBottom:6}}>Clinician Assessment</div>
                    <div style={{fontSize:14,lineHeight:1.55}}>{currentResult.doctor_notes}</div>
                  </div>
                )}
              </div>

              <div>
                {!currentResult ? (
                  <div className="card readout">
                    <div className="placeholder">
                      <div style={{fontSize:15,fontWeight:600,color:"var(--ink)",marginBottom:6}}>Ready for analysis</div>
                      Upload a wound photo on the left to inspect ML segmentation, Wagner grading, and infection metrics.
                    </div>
                  </div>
                ) : (
                  <DynamicReadout visitData={currentResult} selectedModel={selectedModel} />
                )}
              </div>
            </div>
          </div>
        )}

        {activeTab === "history" && (
          <div>
            <div className="page-head">
              <div>
                <h2>Visit History</h2>
                <p>Select any recorded scan to inspect overlays, metrics, and clinician notes.</p>
              </div>
              <button className="ghost" onClick={loadHistory} disabled={historyLoading}>{historyLoading ? "Refreshing..." : "Refresh"}</button>
            </div>
            <div className="card" style={{padding:20}}>
              {history.length===0 && <p style={{color:"var(--ink-faint)",fontSize:13.5,margin:0}}>No scans yet. Upload your first wound photograph to begin.</p>}
              {history.map(v=>{
                const ref = v.public_id || String(v.visit_id);
                const isLoadingRow = loadingVisitId === ref || loadingVisitId === String(v.visit_id);
                return (
                  <div key={v.visit_id} className={`hist-item ${isLoadingRow ? 'loading-row' : ''}`} style={{cursor:"pointer"}} onClick={()=>openPast(ref)}>
                    <span className="mono">{isLoadingRow ? "Loading..." : "#" + ref}</span>
                    <span className="mono">{new Date(v.created_at).toLocaleDateString()}</span>
                    <span className="mono">{v.coverage_pct?.toFixed(2)}%</span>
                    <span className="mono" style={{color:'var(--ink)'}}>{stripEmoji(v.severity_label) || 'UNKNOWN'}</span>
                    <span className={`status ${v.review_status}`}>{v.review_status}</span>
                  </div>
                );
              })}
            </div>
          </div>
        )}

        <div style={{display: activeTab === "progression" ? "block" : "none"}}>
          <div className="page-head">
            <div>
              <h2>Progression Studio</h2>
              <p>Simulate 30-day wound trajectories or compare two visits side-by-side.</p>
            </div>
          </div>
          <ProgressionPanel token={token} history={history} />
        </div>

        {activeTab === "messages" && (
          <div>
            <div className="page-head">
              <div>
                <h2>Messages</h2>
                <p>{doctorInfo?.assigned ? `Direct consultation with Dr. ${doctorInfo.full_name}` : "Assign a doctor in Care Team to start messaging."}</p>
              </div>
            </div>
            <ChatPanel
              fetchUrl={doctorUserId ? "/messages/patient/thread" : null}
              token={token}
              myUserLabel={name}
              myUserId={myUserId}
              otherUserId={doctorUserId}
              title={doctorInfo?.assigned ? `Dr. ${doctorInfo.full_name}` : "No doctor assigned"}
              height={540}
            />
          </div>
        )}

        {activeTab === "doctor" && (
          <div>
            <div className="page-head">
              <div>
                <h2>Care Team</h2>
                <p>Select or update the verified clinician assigned to your case.</p>
              </div>
            </div>
            <div className="card" style={{padding:24,maxWidth:540}}>
              {doctorInfo?.assigned && !changingDoctor ? (
                <div style={{display:"flex",justifyContent:"space-between",alignItems:"center",gap:14}}>
                  <div>
                    <div className="eyebrow" style={{marginBottom:4}}>Assigned Clinician</div>
                    <div style={{fontSize:18,fontWeight:700}}>Dr. {doctorInfo.full_name}</div>
                    <div style={{fontSize:13,color:"var(--ink-dim)",marginTop:3}}>{doctorInfo.specialty || "General"}</div>
                  </div>
                  <button className="ghost" onClick={()=>setChangingDoctor(true)}>Change</button>
                </div>
              ) : (
                <div>
                  <div className="eyebrow">{doctorInfo?.assigned ? "Select a new doctor" : "Select a verified doctor"}</div>
                  <select id="new_doctor_select" name="new_doctor_id" value={newDoctorId} onChange={e=>setNewDoctorId(e.target.value)}>
                    <option value="" disabled>Choose a doctor…</option>
                    {doctorList.map(d=><option key={d.doctor_id} value={d.doctor_id}>Dr. {d.full_name} — {d.specialty}</option>)}
                    {doctorList.length===0 && <option value="" disabled>No verified doctors available yet</option>}
                  </select>
                  <div style={{display:"flex",gap:10}}>
                    <button className="primary" onClick={saveDoctorChange} disabled={!newDoctorId}>Save Clinician</button>
                    {doctorInfo?.assigned && <button className="ghost" onClick={()=>setChangingDoctor(false)}>Cancel</button>}
                  </div>
                </div>
              )}
              {doctorMsg && <p style={{fontSize:13,color:"var(--teal)",marginTop:12,marginBottom:0}}>{doctorMsg}</p>}
            </div>
          </div>
        )}

        <p className="disclaimer">For educational and clinical research support only. Not a standalone medical diagnosis.</p>
      </main>
    </div>
  );
}
