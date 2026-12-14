function BrandMark(){
  return (
    <div style={{display:"flex",alignItems:"center",gap:10}}>
      <div className="brand-mark">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#000" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
          <path d="M22 12h-4l-3 9L9 3l-3 9H2"/>
        </svg>
      </div>
      <div className="brand-stack">
        <span className="brand-big">DFU</span>
        <span className="brand-small">Analyser</span>
      </div>
    </div>
  );
}

function CopyTokenButton({text}){
  const [copied, setCopied] = useState(false);
  if(!text) return null;
  const copy = (e) => {
    e.stopPropagation();
    navigator.clipboard?.writeText(String(text)).then(()=>{
      setCopied(true);
      setTimeout(()=>setCopied(false), 1500);
    }).catch(()=>{});
  };
  return (
    <button type="button" className="copy-btn" onClick={copy} title="Copy visit ID">
      <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
        <rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>
      </svg>
      <span>{copied ? "Copied!" : "Copy"}</span>
    </button>
  );
}

function AccountMenu({name, subtitle, onCareTeam, careTeamLabel, onLogout}){
  const [open, setOpen] = useState(false);
  const ref = React.useRef(null);

  useEffect(()=>{
    const onDocClick = (e) => {
      if(ref.current && !ref.current.contains(e.target)) setOpen(false);
    };
    document.addEventListener("mousedown", onDocClick);
    return ()=>document.removeEventListener("mousedown", onDocClick);
  },[]);

  const initials = (name || "U").split(" ").map(s=>s[0]).join("").slice(0,2).toUpperCase();

  return (
    <div className="acct-wrap" ref={ref}>
      <button type="button" className="acct-btn" onClick={()=>setOpen(o=>!o)}>
        <span className="avatar">{initials}</span>
        <span>{name || "Account"}</span>
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" style={{opacity:0.6}}>
          <polyline points="6 9 12 15 18 9"/>
        </svg>
      </button>
      {open && (
        <div className="acct-menu">
          <div className="acct-head">
            <div className="acct-name">{name || "Account"}</div>
            {subtitle && <div className="acct-sub">{subtitle}</div>}
          </div>
          {onCareTeam && (
            <button type="button" className="acct-item" onClick={()=>{setOpen(false); onCareTeam();}}>
              <span>{careTeamLabel || "My Doctor"}</span>
              <span style={{color:"var(--ink-faint)"}}>›</span>
            </button>
          )}
          <button type="button" className="acct-item danger" onClick={()=>{setOpen(false); onLogout();}}>
            <span>Sign out</span>
          </button>
        </div>
      )}
    </div>
  );
}

function RadialGauge({value, color, size=82}){
  const pct = Math.max(0, Math.min(100, Number(value) || 0));
  const stroke = 7;
  const r = (size - stroke) / 2;
  const circ = 2 * Math.PI * r;
  const offset = circ - (pct / 100) * circ;
  return (
    <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} style={{flexShrink:0}}>
      <circle cx={size/2} cy={size/2} r={r} fill="none" stroke="rgba(255,255,255,0.08)" strokeWidth={stroke}/>
      <circle
        cx={size/2} cy={size/2} r={r} fill="none" stroke={color || "var(--teal)"} strokeWidth={stroke}
        strokeLinecap="round" strokeDasharray={circ} strokeDashoffset={offset}
        transform={`rotate(-90 ${size/2} ${size/2})`}
        style={{transition:"stroke-dashoffset .55s cubic-bezier(.2,.7,.2,1)"}}
      />
      <text x="50%" y="52%" textAnchor="middle" dominantBaseline="middle" fill="var(--ink)" fontSize="16" fontWeight="700" className="mono">
        {pct.toFixed(0)}
      </text>
    </svg>
  );
}

function Bar({name,value,max,tint}){
  const pct = Math.min(100,(value/max)*100);
  return (
    <div className="featrow">
      <div className="featrow-top"><span className="name">{name}</span><span className="mono">{value.toFixed(1)}%</span></div>
      <div className="track"><div className="fill" style={{width:pct+"%",background:tint}}/></div>
    </div>
  );
}

function SummaryBento({visitData, selectedModel, onSelectModel}){
  if(!visitData) return null;
  const hasP1 = Boolean(visitData.phase1);
  const hasP2 = Boolean(visitData.phase2);
  const active = (selectedModel === "phase2" && hasP2) ? "phase2" : (hasP1 ? "phase1" : (hasP2 ? "phase2" : null));
  const data = active === "phase2" ? visitData.phase2 : visitData.phase1;
  if(!data) return null;

  const {infection, coverage_pct, severity_label, wagner} = data;

  return (
    <div style={{marginBottom:22}}>
      <div style={{display:"flex",justifyContent:"space-between",alignItems:"center",gap:12,marginBottom:14,flexWrap:"wrap"}}>
        <div className="eyebrow" style={{marginBottom:0}}>Diagnostic Engine</div>
        <div className="seg-toggle" role="tablist" aria-label="Analysis Model">
          <button type="button" className="seg-btn" aria-selected={active==="phase2"} disabled={!hasP2} onClick={()=>onSelectModel("phase2")}>
            ML Pipeline
          </button>
          <button type="button" className="seg-btn" aria-selected={active==="phase1"} disabled={!hasP1} onClick={()=>onSelectModel("phase1")}>
            Heuristic
          </button>
        </div>
      </div>

      <div className="bento-3">
        <div className="bento-card" style={{flexDirection:"row",alignItems:"center",gap:16}}>
          <div>
            <div className="eyebrow" style={{marginBottom:4}}>Infection Risk</div>
            <div style={{fontSize:16,fontWeight:700,color:infection.color}}>{stripEmoji(infection.level)}</div>
            <div style={{fontSize:12,color:"var(--ink-dim)",marginTop:4}}>Score out of 100</div>
          </div>
          <RadialGauge value={infection.score} color={infection.color} />
        </div>

        <div className="bento-card">
          <div className="eyebrow" style={{marginBottom:4}}>Ulcer Coverage</div>
          <div style={{fontSize:30,fontWeight:700,letterSpacing:"-0.02em"}} className="mono">
            {coverage_pct.toFixed(2)}<span style={{fontSize:15,color:"var(--ink-dim)",fontWeight:500}}>%</span>
          </div>
          <div style={{fontSize:12.5,color:"var(--ink-dim)",marginTop:6}}>
            Size rating: <b style={{color:"var(--ink)"}}>{stripEmoji(severity_label)}</b>
          </div>
        </div>

        <div className="bento-card">
          <div className="eyebrow" style={{marginBottom:4}}>Wagner Grade</div>
          {wagner ? (
            <>
              <div style={{display:"flex",alignItems:"center",gap:8}}>
                <span className="sev-chip" style={{background:wagner.color}}/>
                <span style={{fontSize:18,fontWeight:700,color:wagner.color}}>Grade {wagner.grade}</span>
                {wagner.confidence != null && (
                  <span className="mono" style={{fontSize:11,color:"var(--ink-dim)",marginLeft:"auto"}}>{wagner.confidence}% conf</span>
                )}
              </div>
              <div style={{fontSize:12,color:"var(--ink-dim)",marginTop:6,lineHeight:1.4}}>{wagner.description}</div>
            </>
          ) : (
            <div style={{fontSize:13,color:"var(--ink-dim)"}}>Not available</div>
          )}
        </div>
      </div>
    </div>
  );
}

function DynamicReadout({visitData, selectedModel}){
  if(!visitData) return null;
  const hasP1 = Boolean(visitData.phase1);
  const hasP2 = Boolean(visitData.phase2);
  const active = (selectedModel === "phase2" && hasP2) ? "phase2" : (hasP1 ? "phase1" : (hasP2 ? "phase2" : null));
  const data = active === "phase2" ? visitData.phase2 : visitData.phase1;
  if(!data) return null;

  const {infection, features} = data;
  return (
    <div className="card readout">
      <div className="rd-section" style={{display:"flex",justifyContent:"space-between",alignItems:"center"}}>
        <div>
          <div className="eyebrow" style={{marginBottom:2}}>Feature Breakdown</div>
          <div style={{fontSize:14,fontWeight:600}}>{active==="phase2" ? "ML Tissue & Morphology" : "Heuristic Color & Texture"}</div>
        </div>
        <span className="status" style={{color:infection.color}}>{active==="phase2" ? "Phase 2" : "Phase 1"}</span>
      </div>

      {infection.override && (
        <div className="rd-section" style={{paddingTop:12,paddingBottom:12}}>
          <div className="warn" style={{marginTop:0}}>Clinical override: {stripEmoji(infection.override)}</div>
        </div>
      )}

      {features && (
        <div className="rd-section">
          {Object.entries(features).map(([k,v])=>
            <Bar key={k} name={k} value={v} max={FEATURE_MAX[k]||100} tint={FEATURE_TINT[k]||"var(--teal)"}/>
          )}
        </div>
      )}
    </div>
  );
}
