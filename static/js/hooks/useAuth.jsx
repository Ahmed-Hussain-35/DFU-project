function useAuth(){
  const [token,setToken] = useState(sessionStorage.getItem("dfu_token"));
  const [role,setRole] = useState(sessionStorage.getItem("dfu_role"));
  const [name,setName] = useState(sessionStorage.getItem("dfu_name"));
  const [userId,setUserId] = useState(sessionStorage.getItem("dfu_user_id") ? Number(sessionStorage.getItem("dfu_user_id")) : null);
  const [isVerified,setIsVerified] = useState(sessionStorage.getItem("dfu_verified")==="true");
  const login = (t,r,n,v,uid) => {
    sessionStorage.setItem("dfu_token",t); sessionStorage.setItem("dfu_role",r); sessionStorage.setItem("dfu_name",n||"");
    sessionStorage.setItem("dfu_verified", v?"true":"false");
    if(uid!=null) sessionStorage.setItem("dfu_user_id", String(uid));
    setToken(t); setRole(r); setName(n); setIsVerified(!!v); setUserId(uid!=null?Number(uid):null);
  };
  const updateVerified = (v, uid) => {
    sessionStorage.setItem("dfu_verified", v?"true":"false");
    setIsVerified(!!v);
    if(uid!=null){
      sessionStorage.setItem("dfu_user_id", String(uid));
      setUserId(Number(uid));
    }
  };
  const logout = () => {
    sessionStorage.clear();
    if (typeof syncRoute === "function") syncRoute({}, { replace: true });
    setToken(null); setRole(null); setName(null); setIsVerified(false); setUserId(null);
  };
  return {token,role,name,userId,isVerified,login,updateVerified,logout};
}

