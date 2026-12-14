function _fmtProgDateTime(iso){
  if(!iso) return "";
  const s = String(iso);
  const d = new Date((s.endsWith("Z") || /[+-]\d{2}:?\d{2}$/.test(s)) ? s : s + "Z");
  return d.toLocaleDateString(undefined, { month:"short", day:"numeric", year:"numeric" }) + " · " +
    d.toLocaleTimeString(undefined, { hour:"numeric", minute:"2-digit" });
}

function _readProgStore(){
  try { return JSON.parse(sessionStorage.getItem("dfu_prog_state") || "{}"); }
  catch(_) { return {}; }
}

function ProgressionPanel({token, history}){
  const init = React.useMemo(_readProgStore, []);
  const [oldId, setOldId] = useState(init.oldId || "");
  const [newId, setNewId] = useState(init.newId || "");
  const [oldSearch, setOldSearch] = useState(init.oldSearch || "");
  const [newSearch, setNewSearch] = useState(init.newSearch || "");
  const [phase, setPhase] = useState(init.phase || "phase2");
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    try {
      sessionStorage.setItem("dfu_prog_state", JSON.stringify({ oldId, newId, oldSearch, newSearch, phase }));
    } catch(_) {}
  }, [oldId, newId, oldSearch, newSearch, phase]);

  const eligibleVisits = history.filter(v => (v.phases_run || "phase1").includes(phase));
  const _normRef = (val) => String(val || "").trim().replace(/^#/, "");
  const _visitRef = (v) => v.public_id || String(v.visit_id);

  useEffect(() => {
    if (oldId && !eligibleVisits.some(v => _visitRef(v) === String(oldId) || String(v.visit_id) === String(oldId))) setOldId("");
    if (newId && !eligibleVisits.some(v => _visitRef(v) === String(newId) || String(v.visit_id) === String(newId))) setNewId("");
  }, [history, phase]);

  const handleOldSearch = (val) => {
    setOldSearch(val);
    const q = _normRef(val).toLowerCase();
    if (!q) return;
    const match = eligibleVisits.find(v => (v.public_id && v.public_id.toLowerCase() === q) || String(v.visit_id) === q);
    if (match) setOldId(_visitRef(match));
  };

  const handleNewSearch = (val) => {
    setNewSearch(val);
    const q = _normRef(val).toLowerCase();
    if (!q) return;
    const match = eligibleVisits.find(v => (v.public_id && v.public_id.toLowerCase() === q) || String(v.visit_id) === q);
    if (match) setNewId(_visitRef(match));
  };

  const resolvedOld = _normRef(oldSearch) || oldId;
  const resolvedNew = _normRef(newSearch) || newId;

  const performAnalysis = async()=>{
      if(phase === "phase2" && (!resolvedOld || !resolvedNew)) return;
      if(phase === "phase1" && !resolvedOld) return;
      setError(null);
      setLoading(true);
      try {
         let res, json;
         if (phase === "phase1") {
             res = await fetch(API+`/visits/${encodeURIComponent(resolvedOld)}/simulate`, {
                 method: "POST",
                 headers: {"Content-Type": "application/json", Authorization: "Bearer "+token}
             });
         } else {
             res = await fetch(API+"/visits/compare", {
                 method: "POST",
                 headers: {"Content-Type": "application/json", Authorization: "Bearer "+token},
                 body: JSON.stringify({old_visit_id: resolvedOld, new_visit_id: resolvedNew, phase})
             });
         }
         json = await res.json();
         if(!res.ok) throw new Error(json.detail || "Execution failed");
         setData({...json, phase});
      } catch(e) { setError(e.message); }
      setLoading(false);
  };

  return (
      <div style={{marginBottom:30}}>
         <div className="card" style={{padding:22}}>
             <div style={{display:'flex', justifyContent:'space-between', alignItems:'center', gap:14, flexWrap:'wrap', marginBottom:18, paddingBottom:16, borderBottom:'1px solid var(--line)'}}>
               <div style={{display:'flex', flexDirection:'column', minWidth:200}}>
                 <label htmlFor="prog_model_phase" className="eyebrow" style={{marginBottom:6}}>Model Type</label>
                 <select id="prog_model_phase" name="model_phase" value={phase} onChange={e=>{setPhase(e.target.value); setData(null); setError(null);}} style={{marginBottom:0}}>
                     <option value="phase2">Comparison Model (Phase 2)</option>
                     <option value="phase1">Simulation Model (Phase 1)</option>
                 </select>
               </div>
               <button className="primary" onClick={performAnalysis} disabled={loading || (phase==="phase2" ? (!resolvedOld || !resolvedNew) : !resolvedOld)}>
                   {loading ? 'Processing...' : (phase === 'phase1' ? 'Run 30-Day Simulation' : 'Compare Visits')}
               </button>
             </div>

             <div style={{display:'grid', gridTemplateColumns: phase==="phase2" ? '1fr auto 1fr' : '1fr', gap:16, alignItems:'center'}}>
               <div style={{background:'rgba(255,255,255,0.02)', border:'1px solid var(--line)', borderRadius:16, padding:14}}>
                 <label htmlFor="prog_old_visit" className="eyebrow">{phase === "phase1" ? "Target Simulation Visit" : "OLD Visit"}</label>
                 <select id="prog_old_visit" name="old_visit_id" value={oldId} onChange={e=>{setOldId(e.target.value); setOldSearch("");}} style={{marginBottom:10}}>
                    <option value="">{eligibleVisits.length ? "Select from dropdown..." : `No ${phase} visits in list`}</option>
                    {eligibleVisits.map(v=><option key={v.visit_id} value={_visitRef(v)}>Visit #{_visitRef(v)} ({_fmtProgDateTime(v.created_at)})</option>)}
                 </select>
                 <input
                   id="prog_old_search"
                   name="old_visit_search"
                   className="mono"
                   placeholder="Or paste visit ID / token (e.g. a3f9c012)"
                   value={oldSearch}
                   onChange={e=>handleOldSearch(e.target.value)}
                   style={{marginBottom:0, fontSize:12.5, padding:'9px 12px'}}
                 />
               </div>

               {phase === "phase2" && (
                 <div style={{textAlign:'center', fontWeight:700, fontSize:12, letterSpacing:'0.12em', color:'var(--ink-dim)', padding:'6px 10px', borderRadius:99, background:'rgba(255,255,255,0.05)', border:'1px solid var(--line)'}}>
                   VS
                 </div>
               )}

               {phase === "phase2" && (
                 <div style={{background:'rgba(255,255,255,0.02)', border:'1px solid var(--line)', borderRadius:16, padding:14}}>
                   <label htmlFor="prog_new_visit" className="eyebrow">NEW Visit</label>
                   <select id="prog_new_visit" name="new_visit_id" value={newId} onChange={e=>{setNewId(e.target.value); setNewSearch("");}} style={{marginBottom:10}}>
                      <option value="">{eligibleVisits.length ? "Select from dropdown..." : `No ${phase} visits in list`}</option>
                      {eligibleVisits.map(v=><option key={v.visit_id} value={_visitRef(v)}>Visit #{_visitRef(v)} ({_fmtProgDateTime(v.created_at)})</option>)}
                   </select>
                   <input
                     id="prog_new_search"
                     name="new_visit_search"
                     className="mono"
                     placeholder="Or paste visit ID / token (e.g. b8e2f104)"
                     value={newSearch}
                     onChange={e=>handleNewSearch(e.target.value)}
                     style={{marginBottom:0, fontSize:12.5, padding:'9px 12px'}}
                   />
                 </div>
               )}
             </div>
             {error && <div className="err" style={{marginTop:14, marginBottom:0}}>{error}</div>}
         </div>

         {/* PHASE 1 SIMULATION UI */}
         {data && data.phase === "phase1" && (
             <div id="prog-report" className="card reveal-in" style={{padding:20, marginTop:20}}>
                 <div style={{display:'flex',justifyContent:'space-between',marginBottom:20, alignItems:'center'}}>
                    <h2 style={{margin:0}}>30-Day Progression Simulation (Heuristic-based)</h2>
                 </div>
                 <div style={{
                    background: data.clinical_decision.color === "#c0392b" ? "#2a1010" : "var(--panel2)",
                    border: `1px solid ${data.clinical_decision.color}`,
                    padding: 18, borderRadius: 8, marginBottom: 20
                 }}>
                    <h3 style={{margin:0, color: data.clinical_decision.color}}>
                        {stripEmoji(data.clinical_decision.level)}
                    </h3>
                    <p style={{margin:"8px 0 12px", color:"var(--ink)"}}>{stripEmoji(data.clinical_decision.advice)}</p>
                    <div style={{display:'grid', gridTemplateColumns:'1fr 1fr 1fr', gap:12, fontSize:13}}>
                       <div>
                          <div className="eyebrow" style={{marginBottom:4}}>Wagner Grade</div>
                          <div style={{fontWeight:600}}>
                             {data.wagner ? `G${data.wagner.grade} — ${stripEmoji(data.wagner.title?.split('—')[1]?.trim() || '')}` : '—'}
                          </div>
                       </div>
                       <div>
                          <div className="eyebrow" style={{marginBottom:4}}>Infection</div>
                          <div style={{fontWeight:600, color: data.infection?.color}}>
                             {data.infection ? `${data.infection.score}/100 · ${stripEmoji(data.infection.level)}` : '—'}
                          </div>
                       </div>
                       <div>
                          <div className="eyebrow" style={{marginBottom:4}}>Coverage (Day 0)</div>
                          <div style={{fontWeight:600}} className="mono">
                             {data.coverage_pct != null ? `${data.coverage_pct.toFixed(2)}%` : '—'}
                          </div>
                       </div>
                    </div>
                    {data.infection?.override && (
                       <div className="warn" style={{marginTop:12}}>Warning: {stripEmoji(data.infection.override)}</div>
                    )}
                 </div>
                 <div style={{marginBottom:32}}>
                     <div className="eyebrow" style={{fontSize:12, color:"#27ae60", marginBottom:12}}>
                        WITH TREATMENT — Healing Progression Timeline (Erosion)
                     </div>
                     <div style={{display:'grid', gridTemplateColumns:'repeat(auto-fit, minmax(180px, 1fr))', gap:12}}>
                         {data.healing_timeline.map(frame => (
                             <div key={frame.day} className="card" style={{background:"var(--panel2)", overflow:"hidden", textAlign:"center", border:"1px solid var(--line)"}}>
                                 <div style={{padding:"6px", background:"#0c1418", fontSize:11, color:"var(--ink-dim)"}} className="mono">Day {frame.day}</div>
                                 <div style={{padding:"10px", display:"flex", justifyContent:"center"}}>
                                     <img src={frame.overlay} style={{maxWidth:"100%", height:"120px", borderRadius:4, objectFit:"cover"}} alt={`H Day ${frame.day}`}/>
                                 </div>
                                 <div style={{padding:"0 10px 10px"}}>
                                     <div style={{fontSize:11.5}}>Cov: <b>{frame.coverage_pct.toFixed(2)}%</b></div>
                                     <div style={{fontSize:10.5, color:"#27ae60"}} className="mono">
                                         {frame.change_pct > 0 ? "+" : ""}{frame.change_pct.toFixed(1)}%
                                     </div>
                                 </div>
                             </div>
                         ))}
                     </div>
                 </div>
                 <div style={{marginBottom:24}}>
                     <div className="eyebrow" style={{fontSize:12, color:"#c0392b", marginBottom:12}}>
                        WITHOUT TREATMENT — Deterioration Progression Timeline (Dilation)
                     </div>
                     <div style={{display:'grid', gridTemplateColumns:'repeat(auto-fit, minmax(180px, 1fr))', gap:12}}>
                         {data.worsening_timeline.map(frame => (
                             <div key={frame.day} className="card" style={{background:"var(--panel2)", overflow:"hidden", textAlign:"center", border:"1px solid var(--line)"}}>
                                 <div style={{padding:"6px", background:"#0c1418", fontSize:11, color:"var(--ink-dim)"}} className="mono">Day {frame.day}</div>
                                 <div style={{padding:"10px", display:"flex", justifyContent:"center"}}>
                                     <img src={frame.overlay} style={{maxWidth:"100%", height:"120px", borderRadius:4, objectFit:"cover"}} alt={`W Day ${frame.day}`}/>
                                 </div>
                                 <div style={{padding:"0 10px 10px"}}>
                                     <div style={{fontSize:11.5}}>Cov: <b>{frame.coverage_pct.toFixed(2)}%</b></div>
                                     <div style={{fontSize:10.5, color:"#e74c3c"}} className="mono">
                                         {frame.change_pct > 0 ? "+" : ""}{frame.change_pct.toFixed(1)}%
                                     </div>
                                 </div>
                             </div>
                         ))}
                     </div>
                 </div>
                 <div style={{display:'grid', gridTemplateColumns:'1fr 1fr', gap:16, marginTop:8}}>
                   {data.healing_alert && data.healing_timeline?.length > 0 && (
                     <div className="card" style={{background:'var(--panel2)', border:'1px solid #27ae60', padding:18, borderRadius:10}}>
                       <div className="eyebrow" style={{color:'#27ae60', marginBottom:8}}>HEALING SCENARIO</div>
                       <div style={{fontSize:15, fontWeight:700, color:'#27ae60', marginBottom:12}}>
                         Status: {stripEmoji(data.healing_alert.level)}
                       </div>
                       <div style={{fontSize:13, lineHeight:1.85, color:'var(--ink)'}}>
                         <div style={{display:'flex', justifyContent:'space-between'}}>
                            <span>Wagner Grade</span>
                            <b>G{data.wagner?.grade ?? '—'} {data.wagner?.title ? `(${stripEmoji(data.wagner.title.split('—')[1]?.trim()||'')})` : ''}</b>
                         </div>
                         <div style={{display:'flex', justifyContent:'space-between'}}>
                            <span>Infection</span>
                            <b style={{color:data.infection?.color}}>{stripEmoji(data.infection?.level) || '—'}</b>
                         </div>
                         <div style={{display:'flex', justifyContent:'space-between'}}>
                            <span>Initial Cov</span>
                            <b className="mono">{data.healing_timeline[0].coverage_pct.toFixed(2)}%</b>
                         </div>
                         <div style={{display:'flex', justifyContent:'space-between'}}>
                            <span>Final Cov</span>
                            <b className="mono">{data.healing_timeline[data.healing_timeline.length-1].coverage_pct.toFixed(2)}%</b>
                         </div>
                         <div style={{display:'flex', justifyContent:'space-between'}}>
                            <span>Change</span>
                            <b className="mono" style={{color:'#27ae60'}}>{data.healing_timeline[data.healing_timeline.length-1].change_pct.toFixed(1)}%</b>
                         </div>
                         <div style={{display:'flex', justifyContent:'space-between'}}>
                            <span>Urgency</span>
                            <b>{stripEmoji(data.healing_alert.urgency)}</b>
                         </div>
                       </div>
                       <div style={{marginTop:14, paddingTop:12, borderTop:'1px solid var(--line)', fontSize:12.5, color:'#27ae60'}}>
                         <b>RECOMMENDATION</b><br/>{stripEmoji(data.healing_alert.advice)}
                       </div>
                     </div>
                   )}
                   {data.worsening_alert && data.worsening_timeline?.length > 0 && (
                     <div className="card" style={{background:'var(--panel2)', border:'1px solid #c0392b', padding:18, borderRadius:10}}>
                       <div className="eyebrow" style={{color:'#e74c3c', marginBottom:8}}>WORSENING ALERT</div>
                       <div style={{fontSize:15, fontWeight:700, color:'#e74c3c', marginBottom:12}}>
                         Status: {stripEmoji(data.worsening_alert.level)}
                       </div>
                       <div style={{fontSize:13, lineHeight:1.85, color:'var(--ink)'}}>
                         <div style={{display:'flex', justifyContent:'space-between'}}>
                            <span>Initial Cov</span>
                            <b className="mono">{data.worsening_timeline[0].coverage_pct.toFixed(2)}%</b>
                         </div>
                         <div style={{display:'flex', justifyContent:'space-between'}}>
                            <span>Final Cov</span>
                            <b className="mono">{data.worsening_timeline[data.worsening_timeline.length-1].coverage_pct.toFixed(2)}%</b>
                         </div>
                         <div style={{display:'flex', justifyContent:'space-between'}}>
                            <span>Change</span>
                            <b className="mono" style={{color:'#e74c3c'}}>+{Math.abs(data.worsening_timeline[data.worsening_timeline.length-1].change_pct).toFixed(1)}%</b>
                         </div>
                         <div style={{display:'flex', justifyContent:'space-between'}}>
                            <span>Urgency</span>
                            <b>{stripEmoji(data.worsening_alert.urgency)}</b>
                         </div>
                       </div>
                       <div style={{marginTop:14, paddingTop:12, borderTop:'1px solid var(--line)', fontSize:12.5, color:'#e74c3c'}}>
                         <b>ACTION</b><br/>{stripEmoji(data.worsening_alert.advice)}
                       </div>
                     </div>
                   )}
                 </div>
             </div>
         )}

         {/* PHASE 2 COMPARISON UI */}
         {data && data.phase === "phase2" && (
             <div id="prog-report" className="card reveal-in" style={{padding:20, marginTop:20}}>
                 <div style={{display:'flex',justifyContent:'space-between',marginBottom:20, alignItems:'center'}}>
                    <h2 style={{margin:0}}>Progression Report (Phase 2)</h2>
                 </div>
                 
                 <div style={{display:'grid', gridTemplateColumns:'1fr 1fr', gap:20, marginBottom:20}}>
                    <div className="card" style={{background:'var(--panel2)', padding:10, textAlign:'center'}}>
                        <div className="eyebrow" style={{marginBottom:10}}>Old Visit (#{data.old_visit.public_id || data.old_visit.id}) · {_fmtProgDateTime(data.old_visit.date)}</div>
                        {data.old_visit.data.images?.overlay && (
                            <img src={data.old_visit.data.images.overlay} alt="Old Visit" style={{width:'100%', borderRadius:8, objectFit:'cover', maxHeight:'250px'}} />
                        )}
                    </div>
                    <div className="card" style={{background:'var(--panel2)', padding:10, textAlign:'center'}}>
                        <div className="eyebrow" style={{marginBottom:10}}>New Visit (#{data.new_visit.public_id || data.new_visit.id}) · {_fmtProgDateTime(data.new_visit.date)}</div>
                        {data.new_visit.data.images?.overlay && (
                            <img src={data.new_visit.data.images.overlay} alt="New Visit" style={{width:'100%', borderRadius:8, objectFit:'cover', maxHeight:'250px'}} />
                        )}
                    </div>
                 </div>
                 <div style={{background:(data.verdict.status.includes("DETERIORATING") || data.verdict.status.includes("WORSENING"))?"#2a1010":"#0f2a15", border:`1px solid ${data.verdict.color}`, padding:18, borderRadius:8, marginBottom:20}}>
                    <h3 style={{margin:0, color:data.verdict.color}}>{stripEmoji(data.verdict.status)}</h3>
                    <p style={{margin:"8px 0 0", color:"var(--ink)"}}>{stripEmoji(data.verdict.action)}</p>
                    <p style={{margin:"4px 0 0", fontSize:12, color:"var(--ink-dim)"}}>{stripEmoji(data.verdict.detail)}</p>
                 </div>
                 <div style={{display:'grid', gridTemplateColumns:'1fr 1fr', gap:20, marginBottom:20}}>
                    <div className="rd-section" style={{background:'var(--panel2)', borderRadius:8}}>
                       <div className="eyebrow">OLD VISIT (#{data.old_visit.public_id || data.old_visit.id}) · {_fmtProgDateTime(data.old_visit.date)}</div>
                       <div style={{fontSize:14, margin:'4px 0'}}>Coverage: <b>{data.old_visit.data.coverage_pct.toFixed(2)}%</b></div>
                       <div style={{fontSize:14, margin:'4px 0'}}>Infection: <b style={{color:data.old_visit.data.infection.color}}>{data.old_visit.data.infection.score.toFixed(1)}</b></div>
                       {data.deltas.wagner && <div style={{fontSize:14, margin:'4px 0'}}>Wagner: <b>G{data.deltas.wagner.old}</b></div>}
                    </div>
                    <div className="rd-section" style={{background:'var(--panel2)', borderRadius:8}}>
                       <div className="eyebrow">NEW VISIT (#{data.new_visit.public_id || data.new_visit.id}) · {_fmtProgDateTime(data.new_visit.date)}</div>
                       <div style={{fontSize:14, margin:'4px 0'}}>Coverage: <b>{data.new_visit.data.coverage_pct.toFixed(2)}%</b> <span style={{color:data.deltas.coverage_pct.delta > 0 ? '#e74c3c' : '#27ae60'}}>({data.deltas.coverage_pct.delta>0?'+':''}{data.deltas.coverage_pct.delta.toFixed(2)}%)</span></div>
                       <div style={{fontSize:14, margin:'4px 0'}}>Infection: <b style={{color:data.new_visit.data.infection.color}}>{data.new_visit.data.infection.score.toFixed(1)}</b> <span style={{color:data.deltas.infection_score.delta > 0 ? '#e74c3c' : '#27ae60'}}>({data.deltas.infection_score.delta>0?'+':''}{data.deltas.infection_score.delta.toFixed(1)})</span></div>
                       {data.deltas.wagner && <div style={{fontSize:14, margin:'4px 0'}}>Wagner: <b>G{data.deltas.wagner.new}</b> <span style={{color:data.deltas.wagner.delta > 0 ? '#e74c3c' : '#27ae60'}}>({data.deltas.wagner.delta>0?'+':''}{data.deltas.wagner.delta})</span></div>}
                    </div>
                 </div>
                 <div className="eyebrow">Feature Changes</div>
                 <div style={{display:'grid', gridTemplateColumns:'1fr 1fr', gap:10}}>
                    {Object.entries(data.deltas.features).map(([k,v])=>(
                       <div key={k} style={{background:'var(--panel2)', padding:'10px 14px', borderRadius:6, display:'flex', justifyContent:'space-between', alignItems:'center'}}>
                           <span>{k}</span>
                           <span style={{color:v.trend==="IMPROVED"?"#27ae60":v.trend==="WORSENED"?"#e74c3c":"var(--ink-dim)"}}>
                              {v.old}% → {v.new}% <span style={{fontSize:11}}>({v.delta>0?'+':''}{v.delta}%)</span>
                           </span>
                       </div>
                    ))}
                 </div>
             </div>
         )}
      </div>
  );
}

