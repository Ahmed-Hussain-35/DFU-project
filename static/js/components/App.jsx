function App(){
  const {token,role,name,userId,isVerified,login,updateVerified,logout} = useAuth();
  const isAdminUrl = new URLSearchParams(location.search).get("admin")==="1";
  if(isAdminUrl) return <AdminPanel/>;
  if(!token) return <AuthForm onAuth={login}/>;
  if(role==="admin") return <AdminPanel initialToken={token} initialName={name} initialUserId={userId} onParentLogout={logout}/>;
  return role==="doctor"
    ? <DoctorView token={token} name={name} userId={userId} isVerified={isVerified} updateVerified={updateVerified} logout={logout}/>
    : <PatientView token={token} name={name} userId={userId} updateVerified={updateVerified} logout={logout}/>;
}
