"use strict";
// The opener owns the only poll loop. A browser close after phone confirmation
// must not abort the last exchange or require sharing a login secret with the popup.
let activeLogin=null;
const scanApps={quark:"夸克",uc:"UC 浏览器",ali:"阿里云盘",xunlei:"迅雷",baidu:"百度网盘"};

function loginCard(kind, popup){
  const name=providers[kind];
  const card=element("div","scan-card");
  const title=element("h2","",name+"登录");
  const brand=element("strong","scan-brand","Portal Gun · "+profile.name);
  const hint=element("p","","用手机上的"+scanApps[kind]+" App 扫码，在手机上确认登录。");
  const frame=element("div","scan-code","正在获取二维码…");
  const status=element("p","scan-state","请稍候");
  status.setAttribute("role","status");
  const note=element("p","scan-note","仅扫描自己发起的登录码。授权后会将登录信息加密保存到当前 NAS 账号。请勿转发二维码。");
  card.append(brand,title,hint,frame,status,note);
  if(popup){
    const doc=popup.document;
    popup.opener=null;
    doc.title=name+"登录 · Portal Gun";
    const cancel=button("取消登录",null,cancelLogin);
    card.append(cancel);
    doc.body.replaceChildren(card);
  }else{
    $("sign-inline").replaceChildren(card);
  }
  return {frame,status};
}
function finishLogin(flow){
  if(activeLogin!==flow)return;
  activeLogin=null;
  clearInterval(flow.timer);
  flow.popup?.close();
  $("provider").disabled=false;
  $("sign-status").hidden=true;
  $("sign-options").hidden=false;
  $("sign-inline").replaceChildren();
  $("sign-progress").textContent="";
}
function cancelLogin(){
  const flow=activeLogin;
  if(!flow)return;
  finishLogin(flow);
  if(flow.id)api("drive-login/cancel",{id:flow.id}).catch(()=>{});
}
$("cancel-login").onclick=cancelLogin;
$("focus-login").onclick=()=>activeLogin?.popup?.focus();
window.addEventListener("pagehide",cancelLogin);

async function pollLogin(flow){
  if(flow!==activeLogin)return;
  const closed=!!flow.popup?.closed, now=Date.now();
  const left=Math.max(0,Math.ceil((flow.until-now)/1000));
  const message=flow.scanned?"已扫码，请在手机上确认":"等待扫码";
  flow.status.textContent=message+" · "+left+" 秒";
  if(flow.popup){
    $("focus-login").hidden=closed;
    $("sign-progress").textContent=closed?"正在确认本次登录结果…":message+"，登录成功后窗口会自动关闭。";
  }
  if(flow.polling)return;
  if(!left){
    cancelLogin();notify("二维码已超时，请重新扫码",true);return;
  }
  if(now<flow.next)return;
  flow.polling=true;
  try{
    const result=await api("drive-login/poll",{id:flow.id});
    if(flow!==activeLogin)return;
    if(result.state==="bound"){
      finishLogin(flow);
      await bindingSaved(flow.kind,result,flow.resume,true);
      return;
    }
    // A long poll can deliver the scan first, even if the phone has already confirmed.
    if(closed&&(result.state!=="scanned"||flow.scanned)){
      cancelLogin();
      notify("没有收到登录确认，原有凭据未更改。请重新扫码。",true);
      return;
    }
    flow.scanned=result.state==="scanned";
    flow.next=Date.now()+result.interval*1000;
  }catch(err){
    if(flow===activeLogin){
      cancelLogin();notify(err.message,true);
    }
  }finally{flow.polling=false;}
}

$("scan-login").onclick=async()=>{
  if(activeLogin||busy)return;
  const kind=$("provider").value;
  let folder="";
  if($("transfer").checked){
    const input=$(kind==="baidu"?"baidu-folder":"drive-folder");
    folder=input.value.trim();
    if(!folder){
      input.focus();notify(kind==="baidu"?"请先填写网盘目录":"请先填写云端文件夹 ID",true);return;
    }
  }
  const popup=window.open("/drive-login/"+kind,"_blank","popup,width=440,height=615,resizable=yes,scrollbars=yes");
  const flow={kind,popup,resume:kind==="quark"&&afterBinding};
  activeLogin=flow;
  $("provider").disabled=true;
  $("cookie").value="";
  $("account").querySelector(".feedback").textContent="";
  $("sign-options").hidden=true;
  $("sign-status").hidden=false;
  $("focus-login").hidden=!popup;
  $("sign-progress").textContent=popup?"正在打开登录窗口…":"浏览器未打开新窗口，可直接在这里扫码。";
  try{
    if(popup){
      const deadline=Date.now()+6000;
      while(!popup.closed&&activeLogin===flow&&!popup.document.getElementById("scan-window")){
        if(Date.now()>deadline)throw Error("登录页打开超时，请刷新后重试");
        await new Promise(done=>setTimeout(done,50));
      }
      if(activeLogin!==flow)return;
      if(popup.closed){cancelLogin();return;}
    }
    Object.assign(flow,loginCard(kind,popup));
    const data=await api("drive-login/start",{kind,folder});
    flow.id=data.id;
    if(activeLogin!==flow){
      await api("drive-login/cancel",{id:data.id});return;
    }
    if(popup?.closed){cancelLogin();return;}
    const qr=element("img");
    qr.alt=providers[kind]+"登录二维码";
    qr.src="data:image/png;base64,"+data.png;
    flow.frame.replaceChildren(qr);
    flow.until=Date.now()+data.expires*1000;
    flow.next=Date.now()+data.interval*1000;
    flow.timer=setInterval(()=>pollLogin(flow),400);
    pollLogin(flow);
  }catch(err){
    if(flow===activeLogin){cancelLogin();notify(err.message,true);}
  }
};
