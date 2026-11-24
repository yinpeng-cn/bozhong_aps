(()=>{
  const init=()=>{
    const $=(s,r=document)=>r.querySelector(s);
    const pop=$('#bzNoticePop'),close=$('#bzNoticeClose'),account=$('#topUserMenu'),acct=$('#bzAccountPop');
    const hide=()=>{pop?.classList.remove('show');acct?.classList.remove('show');account?.classList.remove('active')};
    account?.addEventListener('click',e=>{e.stopPropagation();pop?.classList.remove('show');acct?.classList.toggle('show');account.classList.toggle('active')});
    close?.addEventListener('click',hide);
    document.addEventListener('click',e=>{if(!e.target.closest('#bzNoticePop,#topNoticeBtn,#bzAccountPop,#topUserMenu'))hide()});
    $('#bzNoticeAll')?.addEventListener('click',()=>{pop?.classList.remove('show');window.toast?.('通知中心已展示当前未读与历史提醒')});
    $('#bzAccountSettings')?.addEventListener('click',()=>{hide();document.querySelector('[data-page="settings"]')?.click()});
    const mask=$('#bzLoginMask'),user=$('#bzLoginUser'),pwd=$('#bzLoginPassword');
    const formatLoginTime=value=>{if(!value)return '—';const date=new Date(value);if(Number.isNaN(date.getTime()))return String(value).replace('T',' ').slice(0,16);return date.toLocaleString('zh-CN',{hour12:false}).replace(/\//g,'-').slice(0,16)};
    const applyUser=(info={})=>{const id=info.c_user_id||info.userId||info.sub||'—',name=info.c_display_name||info.displayName||info.c_username||info.username||id,role=info.c_role_code||info.role||(id==='—'?'readonly':'planner'),roles=Array.isArray(info.roles)&&info.roles.length?info.roles:[role];window.BZCurrentUser={id,displayName:name,role,roles,permissions:info.permissions||{},dataScopes:info.dataScopes||info.scopeBindings||[]};window.BZAccess?.setUser?.({...info,roles});['#currentUserName','#topUserName','#accountUserName'].forEach(sel=>$(sel)&&( $(sel).textContent=name ));$('#accountUserId')?.replaceChildren(document.createTextNode(id));$('#accountDisplayName')?.replaceChildren(document.createTextNode(name));$('#accountLastLogin')?.replaceChildren(document.createTextNode(formatLoginTime(window.localStorage.getItem('bz.lastLoginAt')||window.sessionStorage.getItem('bz.lastLoginAt'))));window.BZAccess?.refresh?.();};
    const decodeToken=(token)=>{try{const part=String(token).split('.')[1];return part?JSON.parse(atob(part.replace(/-/g,'+').replace(/_/g,'/'))):{};}catch{return{};}};
    const restoreLogin=()=>{const token=window.localStorage.getItem('bz.accessToken')||window.sessionStorage.getItem('bz.accessToken');if(!token)return false;window.localStorage.setItem('bz.accessToken',token);let info=decodeToken(token);try{info=JSON.parse(window.localStorage.getItem('bz.currentUser')||'null')||info}catch{}applyUser(info);mask?.classList.remove('show');mask?.setAttribute('aria-hidden','true');document.body.classList.remove('bz-prelogin');return true};
    restoreLogin();
    window.addEventListener('bz:auth-expired',()=>{
      // 旧会话请求可能在新登录完成后才返回 401，不能覆盖新会话并误显示过期提示。
      if(window.localStorage.getItem('bz.accessToken')||window.sessionStorage.getItem('bz.accessToken'))return;
      document.body.classList.add('bz-prelogin');mask?.classList.add('show');mask?.setAttribute('aria-hidden','false');setLoginMessage('登录已失效，请重新登录')
    });
    $('#bzAccountLogout')?.addEventListener('click',()=>{window.localStorage.removeItem('bz.accessToken');window.sessionStorage.removeItem('bz.accessToken');window.localStorage.removeItem('bz.currentUser');window.BZCurrentUser=null;window.BZAccess?.setUser?.({});applyUser({});acct?.classList.remove('show');account?.classList.remove('active');document.body.classList.add('bz-prelogin');mask?.classList.add('show');mask?.setAttribute('aria-hidden','false');if(pwd)pwd.value='';setTimeout(()=>user?.focus(),60)});
    const setLoginMessage=(message,error=true)=>{const node=$('#bzLoginError');if(node){node.textContent=message||'';node.classList.toggle('show',!!message);node.classList.toggle('success',!!message&&!error)}if(message)window.toast?.(message)};
    const submitLogin=async()=>{setLoginMessage('');if(!user?.value.trim()||!pwd?.value.trim()){setLoginMessage('请输入用户账号和登录密码');return}const btn=$('#bzLoginSubmit');if(!window.BZApi){setLoginMessage('登录服务未加载，请刷新页面后重试');return}btn.disabled=true;btn.textContent='登录中…';try{const result=await window.BZApi.login(user.value.trim(),pwd.value);if(!result?.accessToken)throw new Error('登录服务未返回有效会话');const loginAt=new Date().toISOString();localStorage.setItem('bz.accessToken',result.accessToken);sessionStorage.setItem('bz.accessToken',result.accessToken);localStorage.setItem('bz.lastLoginAt',loginAt);sessionStorage.setItem('bz.lastLoginAt',loginAt);const info=result.user||decodeToken(result.accessToken);localStorage.setItem('bz.currentUser',JSON.stringify(info));applyUser(info);mask?.classList.remove('show');mask?.setAttribute('aria-hidden','true');document.body.classList.remove('bz-prelogin');window.dispatchEvent(new CustomEvent('bz:login-success'));window.toast?.('登录成功，欢迎回来')}catch(error){setLoginMessage(error.message||'登录失败')}finally{btn.disabled=false;btn.textContent='登录'}};
    $('#bzLoginSubmit')?.addEventListener('click',submitLogin);
    $('#bzForgotPassword')?.addEventListener('click',()=>window.toast?.('请联系系统管理员重置登录密码'));[user,pwd].forEach(el=>el?.addEventListener('keydown',e=>{if(e.key==='Enter')$('#bzLoginSubmit')?.click()}));
  };
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',init,{once:true});else init();
})();
