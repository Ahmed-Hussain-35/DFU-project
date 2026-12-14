function AuthForm({onAuth}){
  const [mode,setMode] = useState("login");
  const [form,setForm] = useState({email:"",password:"",full_name:"",role:"patient",doctor_id:"",license_number:"",medical_council:""});
  const [licenseFile,setLicenseFile] = useState(null);
  const [error,setError] = useState(null);
  const [busy,setBusy] = useState(false);
  const [doctors,setDoctors] = useState([]);
  const [googleClientId,setGoogleClientId] = useState(null);
  const [configLoaded,setConfigLoaded] = useState(false);
  const [googlePending,setGooglePending] = useState(null);
  const googleBtnRef = React.useRef(null);

  useEffect(()=>{
    fetch(API+"/auth/config").then(r=>r.ok?r.json():{}).then(cfg=>{
      if(cfg.google_client_id) setGoogleClientId(cfg.google_client_id);
    }).catch(()=>{}).finally(()=>setConfigLoaded(true));
  },[]);

  useEffect(()=>{
    if((mode==="register" || googlePending) && form.role==="patient"){
      fetch(API+"/auth/doctors").then(r=>r.json()).then(setDoctors).catch(()=>setDoctors([]));
    }
  },[mode,form.role,googlePending]);

  const handleGoogleResponse = useCallback(async(resp)=>{
    setError(null); setBusy(true);
    try{
      const res = await fetch(API+"/auth/google",{
        method:"POST", headers:{"Content-Type":"application/json"},
        body:JSON.stringify({id_token: resp.credential})
      });
      const data = await res.json();
      if(!res.ok) throw new Error(data.detail || "Google sign-in failed");
      if(data.needs_onboarding){
        setGooglePending({id_token: resp.credential, email: data.email, full_name: data.full_name});
        return;
      }
      onAuth(data.access_token, data.role, data.full_name, data.is_verified, data.user_id);
    }catch(err){ setError(err.message); }
    finally{ setBusy(false); }
  },[onAuth]);

  useEffect(()=>{
    if(!googleClientId || googlePending || !googleBtnRef.current) return;
    let timer = null;
    const initGsi = ()=>{
      if(window.google?.accounts?.id && googleBtnRef.current){
        window.google.accounts.id.initialize({
          client_id: googleClientId,
          callback: handleGoogleResponse,
        });
        googleBtnRef.current.innerHTML = "";
        const btnW = Math.min(340, googleBtnRef.current.offsetWidth || 340);
        window.google.accounts.id.renderButton(googleBtnRef.current, {
          theme: "filled_black", size: "large", width: btnW, shape: "pill", text: "continue_with"
        });
      } else {
        timer = setTimeout(initGsi, 300);
      }
    };
    initGsi();
    return ()=>{ if(timer) clearTimeout(timer); };
  },[googleClientId, googlePending, mode, handleGoogleResponse]);

  const completeGoogleOnboarding = async(e)=>{
    e.preventDefault(); setError(null); setBusy(true);
    try{
      const body = {
        id_token: googlePending.id_token,
        role: form.role,
        doctor_id: (form.role==="patient" && form.doctor_id) ? form.doctor_id : null,
        license_number: form.role==="doctor" ? form.license_number : null,
        medical_council: form.role==="doctor" ? form.medical_council : null,
      };
      const res = await fetch(API+"/auth/google",{
        method:"POST", headers:{"Content-Type":"application/json"},
        body:JSON.stringify(body)
      });
      const data = await res.json();
      if(!res.ok) throw new Error(data.detail || "Failed");
      if(form.role==="doctor" && licenseFile){
        const fd = new FormData(); fd.append("file",licenseFile);
        const up = await fetch(API+"/auth/doctor/upload-license",{method:"POST", headers:{Authorization:"Bearer "+data.access_token}, body:fd});
        if(!up.ok){
          const uErr = await up.json().catch(()=>({}));
          throw new Error(uErr.detail || "Account created, but license upload failed.");
        }
      }
      onAuth(data.access_token, data.role, data.full_name, data.is_verified, data.user_id);
    }catch(err){ setError(err.message); }
    finally{ setBusy(false); }
  };

  const submit = async(e)=>{
    e.preventDefault(); setError(null); setBusy(true);
    try{
      let res;
      if(mode==="register"){
        if(form.password.length < 6) throw new Error("Password must be at least 6 characters");
        const body = {...form, doctor_id: (form.role==="patient" && form.doctor_id) ? form.doctor_id : null};
        res = await fetch(API+"/auth/register",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
      } else {
        const body = new URLSearchParams({username:form.email,password:form.password});
        res = await fetch(API+"/auth/login",{method:"POST",headers:{"Content-Type":"application/x-www-form-urlencoded"},body});
      }
      const data = await res.json();
      if(!res.ok) throw new Error(data.detail || "Failed");
      if(mode==="register" && form.role==="doctor" && licenseFile){
        const fd = new FormData(); fd.append("file",licenseFile);
        const up = await fetch(API+"/auth/doctor/upload-license",{method:"POST", headers:{Authorization:"Bearer "+data.access_token}, body:fd});
        if(!up.ok){
          const uErr = await up.json().catch(()=>({}));
          throw new Error(uErr.detail || "Account created, but license upload failed.");
        }
      }
      onAuth(data.access_token, data.role, data.full_name, data.is_verified, data.user_id);
    }catch(err){ setError(err.message); }
    finally{ setBusy(false); }
  };

  if(googlePending){
    return (
      <div className="auth-center">
        <div className="card authcard" style={{maxWidth:420}}>
          <div className="eyebrow">One last step</div>
          <h2 style={{margin:"0 0 6px"}}>Complete your profile</h2>
          <p style={{fontSize:13,color:"var(--ink-dim)",margin:"0 0 18px"}}>Signed in with Google as <b style={{color:"var(--ink)"}}>{googlePending.email}</b></p>
          {error && <div className="err">{error}</div>}
          <form onSubmit={completeGoogleOnboarding}>
            <select id="g_role" name="role" value={form.role} onChange={e=>setForm({...form,role:e.target.value,doctor_id:""})}>
              <option value="patient">Patient Account</option>
              <option value="doctor">Clinician / Doctor Account</option>
            </select>
            {form.role==="patient" && (
              <select id="g_doctor_id" name="doctor_id" value={form.doctor_id} onChange={e=>setForm({...form,doctor_id:e.target.value})}>
                <option value="">Choose a doctor now (or skip &amp; pick later)…</option>
                {doctors.map(d=><option key={d.doctor_id} value={d.doctor_id}>Dr. {d.full_name} — {d.specialty}</option>)}
              </select>
            )}
            {form.role==="doctor" && (
              <>
                <input id="g_license_number" name="license_number" placeholder="Medical license number" value={form.license_number} onChange={e=>setForm({...form,license_number:e.target.value})}/>
                <input id="g_medical_council" name="medical_council" placeholder="State Medical Council" value={form.medical_council} onChange={e=>setForm({...form,medical_council:e.target.value})}/>
                <div style={{marginBottom:12}}>
                  <label htmlFor="g_license_file" style={{fontSize:12,color:"var(--ink-dim)",display:"block",marginBottom:6}}>License certificate (optional)</label>
                  <button type="button" className="ghost" style={{width:"100%",textAlign:"left",display:"flex",justifyContent:"space-between",alignItems:"center"}} onClick={()=>document.getElementById("g_license_file").click()}>
                    <span style={{overflow:"hidden",textOverflow:"ellipsis",whiteSpace:"nowrap"}}>{licenseFile ? licenseFile.name : "Upload license certificate (JPG, PNG, PDF)"}</span>
                    <span style={{color:"var(--teal)",fontSize:12}}>Browse</span>
                  </button>
                  <input id="g_license_file" name="license_file" type="file" accept="image/*,.pdf" hidden onChange={e=>setLicenseFile(e.target.files[0]||null)}/>
                </div>
              </>
            )}
            <button className="primary" style={{width:"100%"}} disabled={busy}>{busy?"Creating account...":"Continue"}</button>
          </form>
          <div className="switch"><a onClick={()=>{setGooglePending(null);setError(null);}}>Back to sign in</a></div>
        </div>
      </div>
    );
  }

  return (
    <div style={{minHeight:"100vh",display:"flex",flexDirection:"column"}}>
      <header className="topnav">
        <div className="topnav-inner">
          <div className="nav-brand">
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
            <span className="brand-badge">Clinical AI</span>
          </div>
          <span style={{fontSize:12.5,color:"var(--ink-dim)"}}>Diabetic Foot Ulcer Intelligence</span>
        </div>
      </header>

      <div className="auth-hero">
        <div>
          <div className="hero-kicker">Precision Wound Care</div>
          <h1 className="hero-title">Clarity in every scan.</h1>
          <p className="hero-sub">
            Dual-engine diabetic foot ulcer segmentation, automated tissue mapping, Wagner grading, and direct clinician collaboration — designed for speed and clinical confidence.
          </p>
          <div className="hero-feats">
            <div className="hero-feat">
              <b>Dual AI Pipelines</b>
              <span>Switch seamlessly between EfficientNet-B4 ML &amp; heuristic analysis.</span>
            </div>
            <div className="hero-feat">
              <b>30-Day Progression</b>
              <span>Compare healing trajectories or simulate clinical outcomes side-by-side.</span>
            </div>
            <div className="hero-feat">
              <b>Live Care Team</b>
              <span>Message your verified clinician directly with shareable visit tokens.</span>
            </div>
          </div>
        </div>

        <div className="card authcard">
          <div className="seg-toggle" style={{width:"100%",marginBottom:22}}>
            <button type="button" className="seg-btn" style={{flex:1}} aria-selected={mode==="login"} onClick={()=>{setMode("login");setError(null);}}>Sign In</button>
            <button type="button" className="seg-btn" style={{flex:1}} aria-selected={mode==="register"} onClick={()=>{setMode("register");setError(null);}}>Create Account</button>
          </div>

          {error && <div className="err">{error}</div>}
          <form onSubmit={submit}>
            {mode==="register" && (
              <input
                id="auth_full_name"
                name="full_name"
                autoComplete="name"
                placeholder="Full name"
                value={form.full_name}
                onChange={e=>setForm({...form,full_name:e.target.value})}
                required
              />
            )}
            <input
              id="auth_email"
              name="email"
              type="email"
              autoComplete="email"
              placeholder="Email address"
              value={form.email}
              onChange={e=>setForm({...form,email:e.target.value})}
              required
            />
            <input
              id="auth_password"
              name="password"
              type="password"
              autoComplete={mode==="login"?"current-password":"new-password"}
              placeholder={mode==="register"?"Password (min. 6 characters)":"Password"}
              value={form.password}
              onChange={e=>setForm({...form,password:e.target.value})}
              required
            />
            {mode==="register" && (
              <select
                id="auth_role"
                name="role"
                value={form.role}
                onChange={e=>setForm({...form,role:e.target.value,doctor_id:""})}
              >
                <option value="patient">Patient Account</option>
                <option value="doctor">Clinician / Doctor Account</option>
              </select>
            )}
            {mode==="register" && form.role==="patient" && (
              <select
                id="auth_doctor_id"
                name="doctor_id"
                value={form.doctor_id}
                onChange={e=>setForm({...form,doctor_id:e.target.value})}
              >
                <option value="">Choose a doctor now (or skip &amp; pick later)…</option>
                {doctors.map(d=><option key={d.doctor_id} value={d.doctor_id}>Dr. {d.full_name} — {d.specialty}</option>)}
              </select>
            )}
            {mode==="register" && form.role==="doctor" && (
              <>
                <input
                  id="auth_license_number"
                  name="license_number"
                  placeholder="Medical license number"
                  value={form.license_number}
                  onChange={e=>setForm({...form,license_number:e.target.value})}
                />
                <input
                  id="auth_medical_council"
                  name="medical_council"
                  placeholder="State Medical Council"
                  value={form.medical_council}
                  onChange={e=>setForm({...form,medical_council:e.target.value})}
                />
                <div style={{marginBottom:12}}>
                  <label htmlFor="auth_license_file" style={{fontSize:12,color:"var(--ink-dim)",display:"block",marginBottom:6}}>License certificate (optional)</label>
                  <button type="button" className="ghost" style={{width:"100%",textAlign:"left",display:"flex",justifyContent:"space-between",alignItems:"center"}} onClick={()=>document.getElementById("auth_license_file").click()}>
                    <span style={{overflow:"hidden",textOverflow:"ellipsis",whiteSpace:"nowrap"}}>{licenseFile ? licenseFile.name : "Upload license certificate (JPG, PNG, PDF)"}</span>
                    <span style={{color:"var(--teal)",fontSize:12}}>Browse</span>
                  </button>
                  <input
                    id="auth_license_file"
                    name="license_file"
                    type="file"
                    accept="image/*,.pdf"
                    hidden
                    onChange={e=>setLicenseFile(e.target.files[0]||null)}
                  />
                </div>
              </>
            )}
            <button className="primary" style={{width:"100%",marginTop:4}} disabled={busy}>
              {busy ? "Please wait..." : (mode==="login" ? "Sign In" : "Create Account")}
            </button>
          </form>

          {googleClientId ? (
            <div style={{marginTop:16}}>
              <div style={{textAlign:"center",fontSize:11,color:"var(--ink-faint)",margin:"12px 0",textTransform:"uppercase",letterSpacing:".12em"}}>or</div>
              <div ref={googleBtnRef} style={{display:"flex",justifyContent:"center",minHeight:42}}/>
            </div>
          ) : configLoaded ? (
            <div style={{marginTop:16}}>
              <div style={{textAlign:"center",fontSize:11,color:"var(--ink-faint)",margin:"12px 0",textTransform:"uppercase",letterSpacing:".12em"}}>or</div>
              <button
                type="button"
                className="ghost"
                style={{width:"100%",display:"flex",alignItems:"center",justifyContent:"center",gap:10,padding:"10px 16px"}}
                onClick={()=>setError("Google Sign-In needs GOOGLE_CLIENT_ID set in your .env file (or PowerShell $env:GOOGLE_CLIENT_ID) before starting uvicorn.")}
              >
                <svg width="16" height="16" viewBox="0 0 24 24">
                  <path fill="#EA4335" d="M12 10.2v3.9h5.4c-.2 1.2-1.5 3.6-5.4 3.6-3.2 0-5.9-2.7-5.9-6s2.7-6 5.9-6c1.8 0 3.1.8 3.8 1.5l2.6-2.5C16.7 3.1 14.6 2 12 2 6.5 2 2 6.5 2 12s4.5 10 10 10c5.8 0 9.6-4.1 9.6-9.8 0-.7-.1-1.2-.2-1.8H12z"/>
                </svg>
                <span>Continue with Google</span>
              </button>
            </div>
          ) : null}
        </div>
      </div>

      <p className="disclaimer">
        For educational and clinical research support only. Not a standalone medical diagnosis. ·{" "}
        <a href="/privacy.html" style={{color:"var(--ink-dim)",textDecoration:"underline"}}>Privacy Policy</a> ·{" "}
        <a href="/terms.html" style={{color:"var(--ink-dim)",textDecoration:"underline"}}>Terms</a>
      </p>
    </div>
  );
}
