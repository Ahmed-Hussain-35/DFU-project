function _parseUtcDate(iso){
  if(!iso) return new Date();
  const s = String(iso);
  if(s.endsWith("Z") || /[+-]\d{2}:?\d{2}$/.test(s)) return new Date(s);
  return new Date(s + "Z");
}

function _formatDateLabel(d){
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const target = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const diffDays = Math.round((today - target) / 86400000);
  if(diffDays === 0) return "Today";
  if(diffDays === 1) return "Yesterday";
  return d.toLocaleDateString(undefined, { month:"short", day:"numeric", year:"numeric" });
}

function _formatTime(d){
  return d.toLocaleTimeString(undefined, { hour:"numeric", minute:"2-digit" });
}

function ChatPanel({fetchUrl,token,myUserLabel,myUserId,otherUserId,title,height=520,readOnly=false,readOnlyReason="",onMessagesLoaded}){
  const [messages,setMessages] = useState([]);
  const [text,setText] = useState("");
  const [error,setError] = useState(null);
  const [connected,setConnected] = useState(false);
  const [peerOnline,setPeerOnline] = useState(false);
  const boxRef = React.useRef(null);
  const wsRef = React.useRef(null);

  useEffect(()=>{
    setMessages([]);
    setError(null);
    setPeerOnline(false);
    if(!fetchUrl) return;
    let cancelled = false;
    fetch(API+fetchUrl,{headers:{Authorization:"Bearer "+token}})
      .then(r=>r.ok?r.json():[])
      .then(data=>{
        if(!cancelled){
          const list = Array.isArray(data) ? data : [];
          setMessages(list);
          if(onMessagesLoaded) onMessagesLoaded(list);
        }
      })
      .catch(()=>{ if(!cancelled) setMessages([]); });
    return ()=>{ cancelled = true; };
  },[fetchUrl,token]);

  useEffect(()=>{
    if(!otherUserId || readOnly){ setConnected(false); setPeerOnline(false); return; }
    const proto = location.protocol==="https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/ws/chat?token=${encodeURIComponent(token)}`);
    wsRef.current = ws;
    ws.onopen = ()=>{
      setConnected(true);
      setError(null);
      ws.send(JSON.stringify({type:"watch", peer_id: otherUserId}));
    };
    ws.onclose = ()=>{ setConnected(false); setPeerOnline(false); };
    ws.onerror = ()=>setError("Chat connection lost — try refreshing.");
    ws.onmessage = (e)=>{
      const data = JSON.parse(e.data);
      if(data.type === "presence"){
        if(Number(data.user_id) === Number(otherUserId)){
          setPeerOnline(Boolean(data.online));
        }
        return;
      }
      setMessages(prev=>prev.some(m=>m.id===data.id) ? prev : [...prev,data]);
    };
    return ()=>{ ws.close(); };
  },[otherUserId,token,readOnly]);

  useEffect(()=>{ if(boxRef.current) boxRef.current.scrollTop = boxRef.current.scrollHeight; },[messages]);

  const send = ()=>{
    if(readOnly || !text.trim()) return;
    if(!wsRef.current || wsRef.current.readyState!==1){ setError("Not connected yet."); return; }
    wsRef.current.send(JSON.stringify({to_user_id:otherUserId, content:text}));
    setText("");
  };

  const isMine = (m) => myUserId != null ? Number(m.sender_id) === Number(myUserId) : m.sender_name === myUserLabel;

  let lastDateKey = null;

  return (
    <div className="card" style={{padding:0,display:"flex",flexDirection:"column",height,overflow:"hidden"}}>
      <div style={{display:"flex",justifyContent:"space-between",alignItems:"center",padding:"16px 20px",borderBottom:"1px solid var(--line)",background:"rgba(255,255,255,0.02)"}}>
        <div>
          <div style={{fontSize:14.5,fontWeight:600}}>{title || "Messages"}</div>
          {readOnly && <div style={{fontSize:11.5,color:"var(--ink-dim)",marginTop:2}}>{readOnlyReason || "Read-only archive"}</div>}
        </div>
        <span className={"mono fx-live"+((connected && peerOnline && !readOnly)?" on":"")} style={{fontSize:11,color:readOnly?"#ff9f0a":(!otherUserId?"var(--ink-faint)":(!connected?"var(--ink-faint)":(peerOnline?"#30d158":"var(--ink-faint)")))}}>
          {readOnly ? "Read-Only" : (!otherUserId ? "Offline" : (!connected ? "Connecting..." : (peerOnline ? "Live" : "Offline")))}
        </span>
      </div>

      <div ref={boxRef} className="fx-chatlist" style={{flex:1,overflowY:"auto",padding:"18px 20px",display:"flex",flexDirection:"column",gap:10}}>
        {!otherUserId && <p style={{color:"var(--ink-faint)",fontSize:13,margin:"auto"}}>Select a contact to start messaging.</p>}
        {otherUserId && messages.length===0 && <p style={{color:"var(--ink-faint)",fontSize:13,margin:"auto"}}>No messages yet. Say hello below.</p>}
        {messages.map(m=>{
          const mine = isMine(m);
          const d = _parseUtcDate(m.created_at);
          const dateKey = `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;
          const showDate = dateKey !== lastDateKey;
          lastDateKey = dateKey;
          return (
            <React.Fragment key={m.id}>
              {showDate && <div className="chat-date-sep">{_formatDateLabel(d)}</div>}
              <div className={"pop-in fx-msg "+(mine?"mine":"theirs")} style={{alignSelf:mine?"flex-end":"flex-start",maxWidth:"74%"}}>
                {!mine && <div style={{fontSize:11,color:"var(--ink-dim)",marginBottom:3,paddingLeft:4}}>{m.sender_name}</div>}
                <div
                  className={"fx-bubble "+(mine?"clay-mine":"clay-theirs")}
                  style={{
                    background: mine ? "linear-gradient(145deg, var(--teal-2), var(--teal))" : "rgba(255,255,255,0.08)",
                    color: mine ? "#000" : "var(--ink)",
                    fontWeight: mine ? 600 : 400,
                    borderRadius: mine ? "20px 20px 6px 20px" : "20px 20px 20px 6px",
                    padding:"10px 15px 8px",
                    fontSize:13.5,
                    lineHeight:1.45,
                  }}
                >
                  <div>{m.content}</div>
                  <div className="mono" style={{
                    fontSize:10,
                    opacity: mine ? 0.65 : 0.55,
                    textAlign:"right",
                    marginTop:4,
                  }}>
                    {_formatTime(d)}
                  </div>
                </div>
              </div>
            </React.Fragment>
          );
        })}
      </div>

      {readOnly ? (
        <div style={{padding:"14px 18px",borderTop:"1px solid var(--line)",background:"rgba(255,159,10,0.06)",textAlign:"center",fontSize:12.5,color:"#ffb84d"}}>
          {readOnlyReason || "You can view past messages, but cannot send new messages because this patient selected another clinician."}
        </div>
      ) : (
        <div className="fx-composer" style={{display:"flex",gap:10,padding:"14px 18px",borderTop:"1px solid var(--line)",background:"rgba(255,255,255,0.02)"}}>
          <input
            id="chat_message_input"
            name="chat_message"
            placeholder={otherUserId ? "Message…" : "Select a contact first…"}
            value={text}
            onChange={e=>setText(e.target.value)}
            onKeyDown={e=>e.key==="Enter" && send()}
            style={{marginBottom:0,borderRadius:99,padding:"10px 16px"}}
            disabled={!otherUserId}
          />
          <button className="primary chat-send" onClick={send} disabled={!otherUserId}>Send</button>
        </div>
      )}
      {error && <div style={{padding:"0 18px 12px"}}><div className="err" style={{marginBottom:0}}>{error}</div></div>}
    </div>
  );
}
