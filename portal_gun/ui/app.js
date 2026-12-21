"use strict";
const $ = id => document.getElementById(id);
// Keep the name visible while a previous server is still serving the console.
const banner = $("banner");
function showBrandText() {
  banner.hidden = true;
  banner.nextElementSibling.hidden = false;
}
banner.addEventListener("error", showBrandText);
if (banner.complete && !banner.naturalWidth) showBrandText();
let setupKey=location.hash.slice(1), csrf="";
sessionStorage.removeItem("console-key");
if (location.hash) history.replaceState(null,"",location.pathname);
setTimeout(()=>{
  if(!$("boot").hidden) $("boot").textContent="正在等待新版服务。若刚完成升级，请在 NAS 重启 Portal Gun 后刷新。";
},4500);
const labels = {queued:"等待下载", saving:"转存中", ready:"正在取链", creating:"提交中", resuming:"续传中",
  downloading:"下载中", seeding:"做种中", releasing:"整理文件", verifying:"校验中", done:"已完成", paused:"已暂停", skipped:"已跳过"};
const names = {pause:"暂停",retry:"继续或重试",prioritize:"置顶",remove:"移除",skip:"跳过",restore:"恢复下载"};
const icons = {pause:"pause",retry:"play",prioritize:"top",remove:"trash",skip:"skip",restore:"refresh"};
const model = {account:"", root:"", jobs:[], tab:"files", folder:"", query:"", share:null,
  files:[], tree:[], chosen:new Set(), selected:new Set(), closed:new Set(), ready:false};
let busy=false, first=true, toastTimer, refreshId=0, lastQueue="";
function element(tag, cls="", text=""){
  const n=document.createElement(tag);
  if(cls) n.className=cls;
  if(text) n.textContent=text;
  return n;
}
function icon(name){
  const svg=document.createElementNS("http://www.w3.org/2000/svg","svg");
  const use=document.createElementNS(svg.namespaceURI,"use");
  svg.setAttribute("class","icon");svg.setAttribute("aria-hidden","true");
  use.setAttribute("href","#i-"+name);svg.append(use);
  return svg;
}
function button(label, symbol, fn, compact=false){
  const n=element("button",compact?"iconbtn":"textbtn");
  n.type="button";n.title=label;n.setAttribute("aria-label",label);
  if(symbol) n.append(icon(symbol));
  if(!compact) n.append(label);
  n.onclick=fn;
  return n;
}
function size(n){
  const index=Math.min(4,Math.max(0,Math.floor(Math.log2(n||1)/10)));
  return (n/1024**index).toFixed(index?2:0)+" "+["B","KiB","MiB","GiB","TiB"][index];
}
function notify(text,error=false){
  const modal=document.querySelector("dialog[open]");
  const feedback=modal?.querySelector(".feedback");
  if(feedback&&(error||modal.id==="details")){
    feedback.classList.toggle("good",!error);
    feedback.textContent=text;return;
  }
  clearTimeout(toastTimer);
  $("toast").hidden=false;$("toast").classList.toggle("err",error);$("toast").textContent=text;
  toastTimer=setTimeout(()=>$("toast").hidden=true,error?7200:3200);
}
async function api(path,data,method="GET",signal){
  const opts={method,signal,headers:{"X-Portal-Session":csrf},cache:"no-store"};
  if(data!==undefined){
    const file=data instanceof Blob;
    opts.method="POST";opts.headers["Content-Type"]=file?"application/x-bittorrent":"application/json";
    opts.body=file?data:JSON.stringify(data);
  }
  let res;
  try{res=await fetch("/api/"+path,opts);}
  catch(e){
    if(signal?.aborted) throw e;
    throw Error("无法连接 NAS，请检查下载服务和网络连接");
  }
  if(res.status===401 && csrf) {
    csrf="";location.replace("/");throw Error("登录已过期，请重新登录");
  }
  if(!res.headers.get("content-type")?.includes("application/json")) throw Error("下载服务没有返回有效数据，请检查 NAS 连接");
  const result=await res.json();
  if(!res.ok) throw Error(result.message||"请求失败，请刷新页面后重试");
  return result;
}
async function action(fn,btn,progress){
  if(busy)return notify("正在处理上一个操作，请稍候",true);
  busy=true;
  const old=btn?[...btn.childNodes]:[];
  if(btn){btn.disabled=true;btn.textContent=progress;}
  try{await fn();}
  catch(e){notify(e.message,true);}
  finally{
    busy=false;
    if(btn){btn.replaceChildren(...old);btn.disabled=false;}
    fileSummary();bulkSummary();
  }
}
function modal(id){
  const d=$(id);
  const feedback=d.querySelector(".feedback");
  if(feedback) feedback.textContent="";
  d.showModal();
}
document.querySelectorAll(".close").forEach(b=>b.onclick=()=>b.closest("dialog").close());
const driveWeb={
  quark:{url:"https://pan.quark.cn/list",request:"选择 drive-pc.quark.cn 的 file/sort 请求。"},
  uc:{url:"https://drive.uc.cn/",request:"选择 pc-api.uc.cn 的文件列表请求。"},
  baidu:{url:"https://pan.baidu.com/disk/main",request:"选择 pan.baidu.com 的 api/list 请求。"},
  ali:{url:"https://www.alipan.com/drive/file/all",request:"选择阿里云盘的文件列表请求（如 file/list）。",
    extra:"也支持含 access_token 的单行 JSON，可附 device_id、signature 等字段。"},
  xunlei:{url:"https://pan.xunlei.com/",request:"选择 api-pan.xunlei.com 的文件列表请求。",
    extra:"也支持含 access_token 的单行 JSON，可附 device_id、client_id 等字段。"}
};
function websiteLink(link,kind,fromSettings=false){
  const url=driveWeb[kind].url;
  link.href=url;
  link.target="_blank";
  link.rel="noopener noreferrer";
  link.title="在新窗口打开"+providers[kind]+"官网";
  link.setAttribute("aria-label",link.title);
  link.onclick=event=>{
    if(event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return;
    if(fromSettings)showAccount(kind);
    copyGuide(true);
    // Keep a real link as fallback. A provider window never has access to the console.
    const beside=innerWidth>=1280;
    const width=Math.min(1060,beside?innerWidth-548:Math.round(screen.availWidth*.68));
    const height=Math.min(900,Math.round(screen.availHeight*.9));
    if(width<720)return;
    const left=beside?window.screenX+innerWidth-width-18:(screen.availLeft||0)+screen.availWidth-width;
    const top=(screen.availTop||0)+Math.round((screen.availHeight-height)/2);
    const win=window.open("","_blank","popup,resizable=yes,scrollbars=yes,width="+width+",height="+height+",left="+left+",top="+top);
    if(!win)return;
    win.opener=null;
    win.location.replace(url);
    $("account").classList.toggle("beside",beside);
    event.preventDefault();
  };
}
function copyGuide(show){
  $("account-help").hidden=!show;
  $("how-copy").setAttribute("aria-expanded",String(show));
  $("how-copy").textContent=show?"收起说明":"怎么复制？";
}
$("how-copy").onclick=()=>copyGuide($("account-help").hidden);
function clearAccountInputs(){
  for(const id of ["cookie","drive-folder","drive-id","baidu-folder"])$(id).value="";
  $("cookie").setCustomValidity("");
}
function accountFields(){
  const kind=$("provider").value, quark=kind==="quark";
  const web=driveWeb[kind], token=!!web.extra;
  const saved=quark?model.account:model.sources?.[kind]?.bound;
  $("account").querySelector(".feedback").textContent="";
  $("account-info").textContent=saved?(quark?"已绑定 · "+model.account:"已加密保存 · 使用时由网盘验证"):
    (quark?"解析夸克分享需要先绑定账号。":"未绑定 · 可先尝试解析公开分享");
  clearAccountInputs();
  $("account").classList.remove("beside");
  copyGuide(false);
  websiteLink($("web-login"),kind);
  $("web-title").textContent="登录"+providers[kind];
  $("web-domain").textContent=new URL(web.url).hostname;
  $("cookie").placeholder=token?"粘贴 Authorization 值或单行 JSON":"粘贴完整的 Cookie 值";
  $("credential-label").textContent=token?"访问令牌（Authorization）":"登录 Cookie";
  $("request-help").textContent=web.request;
  $("header-help").textContent="在「请求标头」里只复制 "+(token?"Authorization":"Cookie")+" 的值，回到这里粘贴。请勿复制整个请求或分享凭据。";
  $("token-help").hidden=!token;
  $("token-help").textContent=web.extra||"";
  $("save-note").textContent="仅限本人凭据。NAS 加密保存，重启后可复用，失效时再更新。";
  $("transfer-option").hidden=!token&&kind!=="baidu";
  $("transfer").checked=!!model.sources?.[kind]?.transfer;
  transferFields();
  $("check").hidden=!quark||!saved;
  $("unbind").hidden=!saved;
  $("bind").textContent=quark?"验证并保存":saved?"更新凭据":"加密保存";
}
function transferFields(){
  const kind=$("provider").value, transfer=$("transfer").checked;
  $("baidu-path").hidden=kind!=="baidu"||!transfer;
  $("baidu-folder").required=!$("baidu-path").hidden;
  $("drive-path").hidden=!driveWeb[kind].extra||!transfer;
  $("ali-drive").hidden=kind!=="ali";
}
$("transfer").onchange=transferFields;
$("cookie").oninput=()=>$("cookie").setCustomValidity("");
$("cookie").onpaste=event=>{
  // Inspect only the user's explicit paste. Never request clipboard access.
  const pasted=event.clipboardData?.getData("text/plain")?.trim();
  if(!pasted)return;
  if(/[\r\n]/.test(pasted)||pasted.length>32768||/^(curl\b|fetch\(|https?:\/\/)/i.test(pasted)){
    event.preventDefault();
    $("cookie").value="";
    $("cookie").setCustomValidity("请只粘贴对应的单行凭据，不能粘贴整条请求、网址或多行内容。");
    $("cookie").reportValidity();
  }
};
function manualCredential(kind,raw,transfer){
  if(!raw||raw.length>32768)throw Error("请填写有效的单行凭据");
  if(!driveWeb[kind].extra){
    if(!/^(?:Cookie:\s*)?[^=\s:;]+=.+/i.test(raw))throw Error("请粘贴 Cookie 的完整值");
    return kind==="baidu"&&transfer?JSON.stringify({cookie:raw,folder_id:$("baidu-folder").value.trim()}):raw;
  }
  if(/^(?:Cookie:|(?:__puus|__pus|BDUSS)=)/i.test(raw)||raw.includes(";"))throw Error("此网盘需填写 Authorization 的值");
  if(!transfer)return raw;
  let data;
  try{data=raw.startsWith("{")?JSON.parse(raw):{access_token:raw};}
  catch{throw Error("请检查凭据 JSON 格式");}
  if(typeof data?.access_token!=="string")throw Error("请填写访问令牌");
  if($("drive-folder").value.trim())data.folder_id=$("drive-folder").value.trim();
  if(kind==="ali"&&$("drive-id").value.trim())data.drive_id=$("drive-id").value.trim();
  if(!data.folder_id||kind==="ali"&&!data.drive_id)throw Error(kind==="ali"?"转存需要云盘 ID 和文件夹 ID":"转存需要文件夹 ID");
  return JSON.stringify(data);
}
let afterBinding=null;
function showAccount(kind="quark",pending=null){
  afterBinding=pending;
  $("provider").value=kind;accountFields();modal("account");
}
$("provider").onchange=accountFields;
$("manage-cookie").onclick=$("account-btn").onclick=()=>showAccount();
$("account").onclose=()=>{
  if($("account").open)return;
  cancelLogin();clearAccountInputs();afterBinding=null;
};
window.addEventListener("pagehide",clearAccountInputs);
function accountChanged(kind){
  const share=model.share;
  if(share && (share.provider===kind||share.groups?.some(group=>group.provider===kind)))resetPreview();
}
async function bindingSaved(kind,r,resume,auto){
  clearAccountInputs();
  const open=$("account").open;
  if(open)$("account").close();
  accountChanged(kind);await refresh();
  const message=auto?providers[kind]+"已登录，凭据已加密保存":providers[kind]+"凭据已保存到 NAS，请清空剪贴板";
  notify(message+(kind==="quark"?"，网盘可用 "+size(r.free):""));
  if(open&&resume&&model.account&&JSON.stringify(resume)===JSON.stringify(shareData()))parseCurrent();
}
$("login").onsubmit=e=>{
  e.preventDefault();
  action(async()=>{
    const kind=$("provider").value,raw=$("cookie").value.trim(),transfer=$("transfer").checked;
    const resume=kind==="quark"&&afterBinding;
    if(kind==="baidu"&&transfer&&!$("baidu-folder").reportValidity())return;
    const credential=manualCredential(kind,raw,transfer);
    if(kind!=="quark"&&!model.sources) throw Error("请先重启 NAS 下载服务以启用多网盘");
    const r=kind==="quark"?await api("account",{cookie:credential}):
      await api("accounts/"+kind,{credential,transfer});
    await bindingSaved(kind,r,resume,false);
  },$("bind"),"保存中…");
};
$("check").onclick=()=>action(async()=>{
  const r=await api("check",{});
  $("account-info").textContent="账号有效 · 夸克网盘可用 "+size(r.free);
},$("check"),"检查中…");
$("unbind").onclick=()=>{
  const kind=$("provider").value;
  if(confirm("确定移除 NAS 上保存的"+$("provider").selectedOptions[0].textContent+"凭证？")) action(async()=>{
    if(kind==="quark") await api("unbind",{});
    else await api("accounts/"+kind,undefined,"DELETE");
    const open=$("account").open;
    if(open)$("account").close();
    accountChanged(kind);await refresh();notify("已移除账号");
  });
};
function updatePath(){
  $("root").textContent=[model.root||"NAS 下载目录",model.folder.replaceAll("/","\\")].filter(Boolean).join("\\");
  $("root").title=$("root").textContent;
}
function useFolder(folder){
  if(model.folder===folder)return;
  model.folder=folder;
  updatePath();
  if(model.share) previewWarnings(model.share.sourceWarnings||[]);
}
$("path-btn").onclick=()=>{
  $("root-note").textContent="个人根目录  "+model.root;
  $("folder").value=model.folder;
  $("default-path").title=profile.folder||"个人根目录";
  modal("location");$("folder").focus();
};
$("default-path").onclick=()=>{$("folder").value=profile.folder;$("folder").focus();};
$("folder-form").onsubmit=e=>{
  e.preventDefault();
  const raw=$("folder").value;
  action(async()=>{
    const {folder}=await api("settings/folder",{folder:raw});
    if(!$("location").open||raw!==$("folder").value)return;
    useFolder(folder);$("location").close();
  },$("confirm-path"),"检查中…");
};
function replaceLink(value,upload=null){
  if(upload||($("link").value&&$("link").value!==value)) $("code").value="";
  model.upload=upload;model.batchLabel=null;
  $("link").value=value;
  $("code").disabled=!!upload;
  resetPreview();
}
function pasteShare(value){
  if(value.split(/\r?\n/).filter(s=>/(?:https?|ftps?|ftpes|ed2k):\/\/|magnet:\?/i.test(s)).length>1) return openBatch(value);
  stopPreview();replaceLink(value.replace(/[\r\n]+/g," ").trim());
}
$("link").onpaste=e=>{
  if(e.clipboardData){e.preventDefault();pasteShare(e.clipboardData.getData("text/plain"));}
};
$("paste").onclick=async()=>{
  try{pasteShare(await navigator.clipboard.readText());}
  catch{notify("请使用 Ctrl+V 粘贴分享链接");}
  $("link").focus();
};
function setTab(name){
  model.tab=name;model.query="";$("search").value="";
  for(const tab of ["files","queue"]){
    $(tab).hidden=tab!==name;$(tab+"-tab").setAttribute("aria-selected",String(tab===name));
  }
  $("refresh").hidden=$("state").hidden=name!=="queue";
  $("limits").hidden=name!=="queue"||!model.protocols;
  $("search").placeholder=name==="queue"?"搜索下载任务":"搜索文件";
  $("search").setAttribute("aria-label",$("search").placeholder);
  if(name==="files") renderFiles();else renderJobs();
}
for(const tab of ["files","queue"]){
  $(tab+"-tab").onclick=()=>setTab(tab);
  $(tab+"-tab").onkeydown=e=>{
    if(!["ArrowRight","ArrowLeft"].includes(e.key)) return;
    e.preventDefault();setTab(tab==="files"?"queue":"files");$(model.tab+"-tab").focus();
  };
}
$("search").oninput=()=>{
  model.query=$("search").value.trim().toLowerCase();
  if(model.tab==="files") renderFiles();else {model.selected.clear();renderJobs();}
};
$("state").onchange=()=>{model.selected.clear();renderJobs();};
function empty(title,sub,link,fn){
  const n=element("div","empty");
  // Static artwork only. User-supplied file names and messages are always text nodes.
  n.innerHTML='<svg viewBox="0 0 144 93" fill="none" aria-hidden="true"><ellipse cx="72" cy="81" rx="51" ry="7" fill="#EDF3FF"/><path d="M28 29Q27 22 34 22H57L66 31H110Q115 31 115 37V74H34Z" fill="#91B2FF"/><rect x="45" y="11" width="55" height="56" rx="5" transform="rotate(8 45 11)" fill="white" stroke="#C1D4FF" stroke-width="2"/><path d="M52 24L81 28M51 31L75 34" stroke="#BCD0FF" stroke-width="3" stroke-linecap="round"/><path d="M28 45Q27 39 34 39H113Q119 39 118 45L111 74Q110 79 104 79H39Q34 79 33 74Z" fill="#DCE8FF" stroke="#A9C5FF" stroke-width="1.5"/><path d="M73 49V66M66 59L73 66L80 59M13 32h9M17.5 27.5v9M117 18h9M121.5 13.5v9" stroke="#6592F9" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/><circle cx="128" cy="58" r="3" fill="#A3BFFF"/></svg>';
  n.append(element("strong","",title),element("span","",sub));
  if(link) n.append(button(link,"",fn));
  return n;
}
function fileType(path,dir=false){
  if(dir) return ["folder","文件夹"];
  const ext=path.split(".").pop().toLowerCase();
  if(/^(mp4|mkv|avi|flv|mov|ts|webm|m4v|wmv)$/.test(ext)) return ["video","视频"];
  if(/^(jpg|jpeg|png|gif|webp|svg|bmp|heic)$/.test(ext)) return ["image","图片"];
  if(/^(mp3|wav|flac|m4a|aac|ogg)$/.test(ext)) return ["music","音频"];
  if(/^(zip|rar|7z|tar|gz|iso)$/.test(ext)) return ["zip","压缩包"];
  return ["file",path.includes(".")&&ext.length<9?ext.toUpperCase():"文件"];
}
function glyph(type){
  const n=element("span","type "+type);n.append(icon(type));return n;
}
function checkbox(label,change){
  const n=element("input");n.type="checkbox";n.setAttribute("aria-label",label);
  n.onchange=()=>change(n.checked);return n;
}
function checkState(box,count,total){
  box.checked=!!total && count===total;
  box.indeterminate=count>0 && count<total;
  box.disabled=!total;
}
function toggle(set,values,on){
  for(const item of values) if(on) set.add(item);else set.delete(item);
}
function tree(files){
  const root={children:[],dirs:new Map()};
  for(const f of files){
    const parts=f.relative.split("/"),name=parts.pop();
    let parent=root,path="";
    for(const part of parts){
      path+=part+"/";
      if(!parent.dirs.has(part)){
        const dir={path,name:part,children:[],dirs:new Map(),files:[],size:0};
        parent.dirs.set(part,dir);parent.children.push(dir);
      }
      parent=parent.dirs.get(part);parent.files.push(f);parent.size+=f.size;
    }
    parent.children.push({name,path:f.relative,files:[f],size:f.size});
  }
  return root.children;
}
function resetPreview(){
  $("source-name").textContent="";
  model.files=[];model.tree=[];model.chosen.clear();model.closed.clear();model.share=null;
  $("preview-warning").hidden=true;renderFiles();
}
let pendingPreview=null;
function stopPreview(){
  pendingPreview?.abort();
}
async function runPreview(fn,label){
  stopPreview();
  const controller=new AbortController();
  pendingPreview=controller;
  const {signal}=controller;
  $("parse").setAttribute("aria-busy","true");
  $("resolve").hidden=true;$("cancel-preview").hidden=false;
  $("preview-status").textContent=label;
  fileSummary();
  try{await fn(signal);}
  catch(e){if(!signal.aborted)notify(e.message,true);}
  finally{
    if(pendingPreview===controller){
      pendingPreview=null;
      $("parse").removeAttribute("aria-busy");
      $("resolve").hidden=false;$("cancel-preview").hidden=true;
      $("preview-status").textContent="";
      fileSummary();
    }
  }
}
$("cancel-preview").onclick=stopPreview;
$("link").oninput=()=>{
  stopPreview();
  if(!$("link").value||$("code").disabled)$("code").value="";
  $("code").disabled=false;model.upload=null;model.batchLabel=null;resetPreview();
};
$("code").oninput=()=>{stopPreview();resetPreview();};
function shareData(){return {link:model.upload||$("link").value.trim(),code:$("code").value.trim()};}
function previewWarnings(warnings){
  $("preview-warning").hidden=!warnings.length;
  $("preview-warning").textContent=warnings.join("\n");
}
function present(share,r,folder){
  if(!r.files.length)throw Error("没有可下载的文件");
  if(!r.files.every(f=>f.key&&f.relative)) throw Error("请重启 NAS 下载服务后重新解析");
  $("task-connections").value="";
  model.share={...share,provider:r.provider};
  model.files=r.files.map(f=>({...f,provider:f.provider||r.provider}));
  model.tree=tree(model.files);
  $("source-name").textContent=r.source_name||"夸克网盘";
  model.chosen.clear();model.closed.clear();
  if(!share.groups&&r.files.length===1)model.chosen.add(r.files[0].key);
  previewWarnings(folder===model.folder?r.warnings:share.sourceWarnings||[]);
  setTab("files");$("file-list").scrollTop=0;
}
async function preview(signal){
  const share=shareData(),folder=model.folder;
  const r=await api("preview",{...share,folder},"POST",signal);
  if(signal.aborted||JSON.stringify(share)!==JSON.stringify(shareData()))return;
  present(share,r,folder);
}
function parseCurrent(){
  if(model.batchLabel&&$("link").value===model.batchLabel) return openBatch();
  if(!model.ready||!model.protocols)return notify("下载服务尚未就绪，请检查 NAS 连接后再试",true);
  const quark=/https?:\/\/(?:pan|drive)\.quark\.cn\//i.test($("link").value);
  if(quark&&!model.account)return showAccount("quark",shareData());
  return runPreview(preview,/^(magnet:|torrent:)/i.test(shareData().link)?"等待元数据…":"解析中…");
}
$("parse").onsubmit=e=>{e.preventDefault();parseCurrent();};
function upload(file){
  if(!model.ready||!model.protocols) return notify("下载服务尚未就绪，请检查 NAS 连接后再试",true);
  if(!file||!file.name.toLowerCase().endsWith(".torrent")||!file.size||file.size>4*1024*1024)
    return notify("请选择不超过 4 MiB 的 .torrent 文件",true);
  runPreview(async signal=>{
    const result=await api("torrent",file,"POST",signal);
    if(signal.aborted)return;
    replaceLink(file.name,result.link);
    await preview(signal);
  },"读取种子…");
}
$("open-torrent").onclick=()=>$("torrent").click();
$("torrent").onchange=()=>{upload($("torrent").files[0]);$("torrent").value="";};
for(const type of ["dragenter","dragover","dragleave","drop"]) $("drop").addEventListener(type,e=>{
  if(!e.dataTransfer.types.includes("Files"))return;
  e.preventDefault();
  $("drop").classList.toggle("over",type==="dragenter"||type==="dragover");
  if(type==="drop")upload(e.dataTransfer.files[0]);
});
function openBatch(raw){
  if(!model.ready||!model.protocols)return notify("下载服务尚未就绪，请检查 NAS 连接后再试",true);
  stopPreview();
  if(raw!==undefined)$("links").value=raw;
  $("batch-count").textContent="";
  modal("batch");$("links").focus();
}
$("open-batch").onclick=()=>openBatch();
$("batch-form").onsubmit=e=>{
  // Close cancels outstanding requests, including slow P2P previews.
  e.preventDefault();
  const rows=$("links").value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
  if(!rows.length||rows.length>16||rows.some(x=>x.length>16384))return notify("请提供 1 到 16 条有效链接",true);
  if(new Set(rows).size!==rows.length)return notify("有重复链接，请先移除重复行",true);
  action(async()=>{
    const controller=new AbortController(),{signal}=controller;
    const cancel=()=>controller.abort();
    $("batch").addEventListener("close",cancel,{once:true});
    $("links").readOnly=true;
    const folder=model.folder,results=[];
    let cursor=0,finished=0;
    const worker=async()=>{
      while(!signal.aborted&&cursor<rows.length){
        const i=cursor++;
        try{results[i]=await api("preview",{link:rows[i],folder},"POST",signal);}
        catch(ex){results[i]={error:ex.message};}
        $("batch-count").textContent="已解析 "+(++finished)+" / "+rows.length;
      }
    };
    try{await Promise.all([worker(),worker(),worker()]);}
    finally{
      $("links").readOnly=false;
      $("batch").removeEventListener("close",cancel);
    }
    if(signal.aborted||!$("batch").open)return;
    const files=[],warnings=[],sourceWarnings=[],groups=[];
    results.forEach((r,i)=>{
      const prefix="第 "+(i+1)+" 条";
      if(r.error){sourceWarnings.push(prefix+" "+r.error);return;}
      groups.push({link:rows[i],index:i,provider:r.provider});
      warnings.push(...r.warnings.map(s=>prefix+" "+s));
      for(const f of r.files)files.push({...f,relative:prefix+" · "+r.source_name.replaceAll("/","／")+"/"+f.relative,
                                        key:i+"-"+f.key,original:f.key,group:i,provider:r.provider});
    });
    warnings.unshift(...sourceWarnings);
    if(!files.length)throw Error(warnings.join("　")||"没有可用文件");
    const label="已解析 "+groups.length+" / "+rows.length+" 条链接";
    $("batch").close();$("link").value=model.batchLabel=label;$("code").value="";$("code").disabled=true;model.upload=null;
    present({groups,sourceWarnings},{files,warnings,source_name:"批量链接"},folder);
  },$("batch-run"),"解析中…");
};
$("download").onclick=()=>action(async()=>{
  const selected=[...model.chosen],share=model.share,folder=model.folder;
  if(!share||!selected.length)return;
  const input=$("task-connections");
  if(!input.parentElement.hidden&&!input.reportValidity())return;
  const override=input.valueAsNumber;
  const groups=share.groups||[{...share,index:undefined}];
  const chosen=model.files.filter(f=>model.chosen.has(f.key)),failed=[],ids=[];
  let count=0;
  for(const group of groups){
    const items=chosen.filter(f=>f.group===group.index);
    if(!items.length)continue;
    try{
      const connections=profile.connection_guides?.[group.provider]&&Number.isInteger(override)?override:undefined;
      const r=await api("jobs/selected",{link:group.link,code:group.code||"",folder,connections,
                                         selected:items.map(f=>f.original||f.key)});
      ids.push(...r.ids);count+=items.length;
      if(model.share===share)toggle(model.chosen,items.map(f=>f.key),false);
    }catch(err){failed.push((share.groups?"第 "+(group.index+1)+" 条 ":"")+err.message);}
  }
  const summary="已加入 "+ids.length+" 个任务，包含 "+count+" 个文件";
  if(model.share===share){
    previewWarnings([...(share.sourceWarnings||[]),...failed]);
    if(failed.length){
      setTab("files");
      $("preview-warning").scrollIntoView({block:"nearest"});
    }else if(ids.length){
      $("state").value="all";model.selected.clear();setTab("queue");
    }
  }
  if(ids.length){
    await refresh();
    if(!failed.length&&model.tab==="queue"){
      const index=visibleJobs.findIndex(j=>j.id===ids[0]);
      const firstNew=$("job-list").children[index];
      if(firstNew)$("job-list").scrollTop=firstNew.offsetTop-$("job-list").offsetTop;
    }
  }
  if(failed.length)notify(ids.length?summary+"，未提交的文件已保留勾选":failed[0],true);
  else notify(summary+(model.held?"，队列暂停中":""));
},$("download"),"提交中…");
function updateTaskThreads(){
  const input=$("task-connections"),panel=$("task-threads");
  const guides=profile?.connection_guides;
  panel.hidden=!guides||!model.files.length;
  if(panel.hidden)return;
  const files=model.chosen.size?model.files.filter(f=>model.chosen.has(f.key)):model.files;
  const items=files.filter(f=>guides[f.provider]);
  const help=$("task-thread-help");
  input.parentElement.hidden=!items.length;
  if(!items.length){
    help.textContent="此类任务由 Gopeed 管理并发，无需指定分段线程。";
    return;
  }
  const kinds=new Set(items.map(f=>f.provider)), kind=items[0].provider;
  const guide=guides[kind];
  const auto=k=>Math.min(profile.connections,profile.source_connections?.[k]??guides[k].default);
  input.max=profile.connections;
  input.placeholder=kinds.size===1?"自动 "+auto(kind):"按来源";
  if(!input.validity.valid){
    help.textContent="请输入 1–"+input.max+" 的整数，留空使用下载偏好。"
      +(input.validity.rangeOverflow&&profile.connections<profile.max_connections?"可在下载偏好中提高个人上限。":"");
    return;
  }
  let low=Infinity, high=0;
  for(const f of items){
    const limit=Math.min(input.valueAsNumber||auto(f.provider),f.connection_cap??profile.connections);
    low=Math.min(low,limit);high=Math.max(high,limit);
  }
  const expected=low===high?String(high):low+"–"+high;
  const note=kinds.size===1?guide.name+" 推荐 "+guide.low+"–"+guide.high:"多来源 · 留空按各自偏好";
  const lower=items.some(f=>(input.valueAsNumber||auto(f.provider))>(f.connection_cap??Infinity));
  const advice=high>1024?" · 超载模式，留意限流与 NAS 负载":
    input.valueAsNumber&&items.some(f=>Math.min(input.valueAsNumber,f.connection_cap??Infinity)>guides[f.provider].high)
      ?" · 超出推荐区间，掉速时请降低线程数":"";
  help.textContent=note+" · 单文件预计上限 "+expected+(lower?"（文件大小或分段限制）":"")+advice
    +(files.length!==items.length?" · 跳过不适用的协议":"");
}
$("task-connections").oninput=updateTaskThreads;
let fileBoxes=[],matchedFiles=[];
function fileSummary(){
  updateTaskThreads();
  const count=model.chosen.size;
  $("n-files").textContent=count;
  const bytes=model.files.reduce((n,f)=>n+(model.chosen.has(f.key)?f.size:0),0);
  const unknown=model.files.some(f=>!f.size&&model.chosen.has(f.key));
  $("total").textContent=unknown?(bytes?size(bytes)+" + 待定":"合并后确定"):size(bytes);
  $("download").disabled=busy||!!pendingPreview||!count||!model.ready;
  $("file-count").hidden=!model.files.length;$("file-count").textContent=model.files.length;
  for(const [box,ids,row] of fileBoxes){
    const n=ids.reduce((c,id)=>c+Number(model.chosen.has(id)),0);
    checkState(box,n,ids.length);row.classList.toggle("selected",n>0&&n===ids.length);
  }
  const shown=matchedFiles.filter(k=>model.chosen.has(k)).length;
  checkState($("pick-files"),shown,matchedFiles.length);
  $("hidden-picks").hidden=count===shown;
  $("hidden-picks").textContent="其中 "+(count-shown)+" 项未显示，清除搜索";
}
$("hidden-picks").onclick=()=>{$("search").value=model.query="";renderFiles();};
$("pick-files").onchange=()=>{toggle(model.chosen,matchedFiles,$("pick-files").checked);fileSummary();};
function renderFiles(){
  fileBoxes=[];
  const frag=document.createDocumentFragment();
  const matched=f=>f.relative.toLowerCase().includes(model.query);
  matchedFiles=model.files.filter(matched).map(f=>f.key);
  function add(item,depth){
    const children=item.files.filter(matched);
    if(!children.length) return;
    const ids=children.map(f=>f.key);
    const dir=!!item.children,open=!model.closed.has(item.path)||!!model.query;
    const [type,kind]=fileType(item.name,dir);
    const row=element("div","grid item-file");
    const box=checkbox("选择 "+item.name,on=>{toggle(model.chosen,ids,on);fileSummary();});
    fileBoxes.push([box,ids,row]);
    const cell=element("div","item");
    for(let i=0;i<Math.min(4,depth);i++) cell.append(element("span","indent"));
    const name=element("button","name");name.title=item.path;
    if(dir){
      const mark=element("span","expand");mark.append(icon(open?"down":"right"));name.append(mark);
      name.setAttribute("aria-expanded",String(open));
      name.onclick=()=>{
        if(model.query){notify("搜索中已展开匹配的目录");return;}
        toggle(model.closed,[item.path],open);renderFiles();
      };
    }else{
      name.append(element("span","indent"));name.onclick=()=>box.click();
    }
    name.append(glyph(type),element("span","title",item.name));cell.append(name);
    if(dir) cell.append(element("small","",String(children.length)));
    const total=children.reduce((n,f)=>n+f.size,0);
    const unknown=children.some(f=>!f.size);
    const bytes=unknown?(total?size(total)+" +":!dir&&children[0].segments?children[0].segments+" 段":"大小待定"):size(total);
    row.append(box,cell,element("span","size",bytes),element("span","kind",kind));
    frag.append(row);
    if(dir&&open) for(const child of item.children) add(child,depth+1);
  }
  for(const entry of model.tree) add(entry,0);
  if(!model.files.length) frag.append(empty("等待解析链接","支持夸克、UC、阿里、迅雷、百度网盘、Dropbox 和 Google Drive","管理网盘账号",()=>showAccount()));
  else if(!matchedFiles.length) frag.append(empty("未找到匹配的文件","试试其他文件名或目录名"));
  $("file-list").replaceChildren(frag);fileSummary();
}
function state(j){
  if(j.phase==="skipped") return "skipped";
  if(j.error) return "error";
  if(["ready","resuming"].includes(j.phase)&&!j.processing) return "queued";
  if(j.phase==="queued"&&j.processing) return "running";
  return ["done","queued","paused"].includes(j.phase)?j.phase:"running";
}
function statusLabel(j){
  if(state(j)==="error") return "需处理";
  if(j.phase==="ready"&&!j.processing) return "等待取链";
  if(j.phase==="resuming"&&!j.processing) return "等待续传";
  if(j.phase==="queued"&&j.processing) return j.provider==="quark"?"准备转存":"准备下载";
  if(j.phase==="ready"&&j.processing&&j.lane==="bt")return "读取种子";
  if(j.phase==="ready"&&j.processing&&j.provider==="hls")return "读取分片";
  return labels[j.phase]||"处理中";
}
function eligible(j,cmd){
  const s=state(j);
  if(cmd==="stop_seed")return j.phase==="seeding"&&!j.error;
  if(cmd==="prioritize") return s==="queued";
  if(cmd==="pause") return s==="queued"||(s==="running"&&j.phase==="downloading");
  if(cmd==="retry"||cmd==="skip") return ["paused","error"].includes(s);
  if(cmd==="remove") return s!=="running";
  return cmd==="restore"&&j.restorable;
}
function manage(cmd,items){
  const rows=items.filter(j=>eligible(j,cmd));
  if(!rows.length) return;
  if(cmd==="remove"&&!confirm("移除这 "+rows.length+" 条任务记录？已下载的文件和云端副本会保留。")) return;
  if(cmd==="skip"&&!confirm("跳过这 "+rows.length+" 个任务？将保留现有文件和云端副本。")) return;
  action(async()=>{
    try{
      await api("queue/"+cmd,{ids:rows.map(j=>j.id)});
      model.selected.clear();
    }finally{
      lastQueue="";await refresh();
    }
    notify("已处理 "+rows.length+" 个任务"+(model.held&&cmd==="retry"?"，继续队列后开始下载":""));
  });
}
let jobBoxes=[],visibleJobs=[];
function bulkSummary(){
  const selected=visibleJobs.filter(j=>model.selected.has(j.id));
  $("bulk").hidden=!selected.length;
  $("n-jobs").textContent="已选 "+selected.length+" 项";
  for(const b of document.querySelectorAll("[data-command]")){
    const count=selected.filter(j=>eligible(j,b.dataset.command)).length;
    b.disabled=busy||!count;b.title="适用于所选任务中的 "+count+" 项";
  }
  for(const [box,id,row] of jobBoxes){
    box.checked=model.selected.has(id);row.classList.toggle("selected",box.checked);
  }
  checkState($("pick-jobs"),selected.length,visibleJobs.length);
}
document.querySelectorAll("[data-command]").forEach(b=>b.onclick=()=>{
  manage(b.dataset.command,visibleJobs.filter(j=>model.selected.has(j.id)));
});
$("pick-jobs").onchange=()=>{toggle(model.selected,visibleJobs.map(j=>j.id),$("pick-jobs").checked);bulkSummary();};
$("clear").onclick=()=>manage("remove",model.jobs.filter(j=>j.phase==="done"));
$("hold").onclick=()=>action(async()=>{
  const result=await api("queue-control",{paused:!model.held});
  await refresh();notify(result.queue_paused?"整个队列已暂停":"队列已继续");
},$("hold"),"处理中…").then(()=>showHold());
function showHold(){
  $("hold").hidden=model.held===undefined;
  $("hold").replaceChildren(icon(model.held?"play":"pause"),model.held?"继续队列":"暂停队列");
}
async function checkSaveLink(a){
  let response;
  try{response=await fetch(a.href,{method:"HEAD",cache:"no-store"});}
  catch{notify("无法连接 NAS，请检查连接后重试",true);return false;}
  if(response.ok)return true;
  if(response.status===410)notify("文件已变更或链接已过期，请刷新队列并确认 NAS 文件仍在原位置",true);
  else notify("另存为链接已失效，请从当前登录会话的队列重新获取",true);
  await refresh();
  return false;
}
async function copyLink(a){
  if(!await checkSaveLink(a))return;
  try{await navigator.clipboard.writeText(a.href);notify("已复制临时链接，仅限当前登录会话使用");}
  catch{prompt("复制另存为链接",a.href);}
}
function saveActions(part,expires,compact=false){
  const a=element("a","textbtn");
  if(!compact)a.append(icon("download"));
  a.append("另存为");a.href=part.url;a.download=part.path.split("/").pop();
  a.title="下载到此设备，链接有效至 "+new Date(expires*1000).toLocaleTimeString();
  a.onclick=async event=>{
    event.preventDefault();
    if(a.getAttribute("aria-busy")==="true")return;
    a.setAttribute("aria-busy","true");
    try{
      // A native download of a 404/410 can otherwise save the error text as the file.
      if(await checkSaveLink(a))a.cloneNode(true).click();
    }finally{a.removeAttribute("aria-busy");}
  };
  return [a,button("复制另存为链接","copy",()=>copyLink(a),true)];
}
function updateDetails(j){
  $("job-name").textContent=j.path.split("/").pop();
  $("job-path").textContent=j.path;
  const bytes=j.phase==="done"?j.size:j.progress;
  $("job-details").textContent=(j.source_name||"夸克网盘")+" · "+statusLabel(j)+" · "+size(bytes)+" / "+(j.size?size(j.size):"大小待定")
    +(j.ranges===false?" · 单连接，不支持续传":"");
  if(j.requested_connections){
    const limit=j.connections||j.connection_limit;
    $("job-details").textContent+="\n请求 "+j.requested_connections+" 线程 · "+(j.gid?"提交上限 ":"预计上限 ")+limit
      +(j.active!=null?" · 正在传输 "+j.active+" 段":"");
  }
  if(j.peers!==undefined)$("job-details").textContent+="\n已连接 "+j.peers+" / "+j.total_peers+" 个节点"+
    (j.seeders==null?"":"，其中 "+j.seeders+" 个做种")+"\n上传 "+size(j.upload_speed)+"/s · 累计 "+size(j.uploaded)+
    (j.provider==="bt"?" · 分享率 "+Number(j.ratio||0).toFixed(2):"");
  $("job-error").textContent=j.error||(j.phase==="done"&&!j.download&&!j.downloads?"下载目录已变更，无法从当前目录另存为。":"");
  const parts=j.downloads||(j.download?[{path:j.path,url:j.download,size:j.size}]:[]);
  const list=$("part-list");
  const version=parts[0]?.url||"";
  if(list.dataset.version===version)return;
  list.dataset.version=version;
  const frag=document.createDocumentFragment();
  for(const part of parts){
    const node=element("div","line part");
    const title=element("span","",part.path+" · "+size(part.size));title.title=part.path;
    node.append(title,...saveActions(part,j.expires,true));frag.append(node);
  }
  list.replaceChildren(frag);
}
function showDetails(j){
  $("details").dataset.job=j.id;
  updateDetails(j);
  modal("details");
  $("details").scrollTop=0;
}
function jobRow(j){
  const row=element("div","grid item-job"),name=j.path.split("/").pop(),s=state(j);
  const box=checkbox("选择 "+name,on=>{toggle(model.selected,[j.id],on);bulkSummary();});
  jobBoxes.push([box,j.id,row]);
  const file=element("div","item"),info=element("div","info");
  const title=element("button","title",name);title.title=j.path;
  title.onclick=()=>showDetails(j);
  if(j.file_count>1)title.textContent=name+" 等 "+j.file_count+" 个文件";
  const folder=j.path.slice(0,-name.length);
  const detail=element("span","detail",(j.source_name||"夸克网盘")+"  ·  "+(j.size?size(j.size):"合并后确定")+(folder?"  ·  "+folder:""));
  detail.title=j.path;
  info.append(title,detail);
  if(s==="error") info.append(element("span","detail err",j.error));
  if(s==="running"&&j.connections) info.append(element("span","detail",j.active+" 段传输中 · 上限 "+j.connections));
  if(s==="running"&&j.peers!==undefined)info.append(element("span","detail",j.peers+" 节点"+
    (j.seeders==null?"":" · "+j.seeders+" 做种")+" · ↑ "+size(j.upload_speed)+"/s"+
    (j.provider==="bt"?" · 分享率 "+Number(j.ratio||0).toFixed(2):"")));
  if(s==="done"&&(j.cloud_copy||j.cleaned)) info.append(element("span","detail",j.cleaned?"云端副本已回收":"云端副本已保留"));
  file.append(glyph(fileType(name)[0]),info);
  const progress=element("div","progress");
  const numbers=element("div","line");
  const amount=s==="done"?j.size:Math.min(j.progress||0,j.size||Infinity);
  numbers.append(element("span","",!j.size?size(amount):amount===j.size?"100%":Math.floor(amount*1000/j.size)/10+"%"),
    element("span","",s==="running"&&j.speed?size(j.speed)+"/s":size(amount)));
  const bar=element("progress",s==="done"?"finished":"");bar.max=j.size;bar.value=amount;
  if(!j.size&&s==="running")bar.removeAttribute("value");
  bar.setAttribute("aria-label",name+" 下载进度");progress.append(numbers,bar);
  const tag=element("span","tag "+s,statusLabel(j));
  if(j.error) tag.title=j.error;
  const actions=element("div","actions");
  function cmd(action,label=names[action],compact=false){
    if(!eligible(j,action)) return;
    const b=button(label,icons[action],()=>manage(action,[j]),compact);
    if(action==="remove") b.classList.add("danger");
    actions.append(b);
  }
  if(s==="done"&&j.downloads?.length){
    actions.append(button("另存为","download",()=>showDetails(j)));
  }else if(j.phase==="seeding"&&!j.error){
    actions.append(button("结束做种","pause",()=>manage("stop_seed",[j])));
  }else if(s==="done"&&j.download){
    actions.append(...saveActions({url:j.download,path:j.path},j.expires));
  }else if(s==="skipped") cmd("restore");
  else if(s==="error"||s==="paused"){cmd("retry",s==="paused"?"继续":"重试");cmd("skip","跳过",true);}
  else {cmd("pause");cmd("prioritize","置顶",true);}
  cmd("remove","移除",true);
  row.append(box,file,progress,tag,actions);return row;
}
function renderJobs(){
  const jobs=model.jobs,filter=$("state").value;
  visibleJobs=jobs.filter(j=>(filter==="all"||state(j)===filter)&&j.path.toLowerCase().includes(model.query));
  model.selected=new Set(visibleJobs.filter(j=>model.selected.has(j.id)).map(j=>j.id));
  jobBoxes=[];
  const frag=document.createDocumentFragment();
  for(const job of visibleJobs) frag.append(jobRow(job));
  if(!jobs.length) frag.append(empty("还没有下载任务","提交文件后，下载进度将显示在这里","选择文件",()=>setTab("files")));
  else if(!visibleJobs.length) frag.append(empty("没有符合条件的任务","请修改筛选条件或搜索内容"));
  $("job-list").replaceChildren(frag);
  const done=jobs.filter(j=>j.phase==="done").length;
  $("summary").textContent=(model.held?"队列已暂停　·　":"")+"共 "+jobs.length+" 项　·　已完成 "+done+" 项";
  $("clear").disabled=!done;bulkSummary();
}
function connect(ok){
  $("network").classList.toggle("ok",ok);
  $("network").querySelector("span").textContent=ok?"NAS 在线":"未连接";
}
function queueNotice(data){
  const warning=$("warning");
  const firstCloud=model.jobs.find(j=>j.lane==="cloud"&&!["done","skipped","paused"].includes(j.phase));
  const blocked=firstCloud?.error&&model.jobs.some(j=>j.lane==="cloud"&&state(j)==="queued");
  let note=data.warning||"",link;
  if(model.held){
    note="队列已暂停，新任务会等待队列继续。";
    link=button("继续队列","play",()=>{if(model.held)$("hold").click();});
  }else if(blocked){
    note="前一项网盘任务出错，后续网盘任务暂时等待。";
    link=button("查看需处理任务","info",()=>{$("state").value="error";setTab("queue");});
  }
  warning.textContent=note;
  if(link)warning.append(link);
  if(link&&data.warning)warning.append("　"+data.warning);
  warning.hidden=!warning.textContent;
}
async function refresh(){
  const request=++refreshId;
  try{
    const data=await api("status");
    if(request!==refreshId) return;
    if(model.account!==data.account) {model.account=data.account;accountChanged("quark");}
    const wasReady=model.ready;
    model.root=data.root;model.jobs=data.jobs;model.ready=!!data.supports_selection;
    if(model.ready!==wasReady)fileSummary();
    $("settings-error").textContent="";
    if($("details").open){
      const job=model.jobs.find(j=>j.id===$("details").dataset.job);
      if(job)updateDetails(job);
      else{$("details").close();notify("该任务已被移除");}
    }
    model.held=data.queue_paused;showHold();
    model.sources=data.sources;
    if(!$("drives").hidden) showDrives();
    model.protocols=!!data.protocols;
    $("limits").hidden=!model.protocols||model.tab!=="queue";
    if(data.slots){
      const cap=data.slots;
      $("limits").replaceChildren(element("span","","并发上限　网盘 "+cap.cloud+"　直链 / 流媒体 "+cap.web+"　BT "+cap.bt+"　电驴 "+cap.ed2k),
        element("span","",(data.upload_kib?"上传上限 "+size(data.upload_kib*1024)+"/s":"上传不限速")+
          "　BT 做种 "+data.seed_seconds+" 秒"+(data.seed_ratio?" 或分享率 "+data.seed_ratio:"")));
    }
    const count=Number(!!model.account)+Object.values(model.sources||{}).filter(s=>s.bound).length;
    $("badge").textContent="网盘账号"+(count?" · "+count:"");
    $("badge").title="管理凭证，已保存 "+count+" 个账号";
    updatePath();connect(true);
    queueNotice(data);
    $("job-count").textContent=model.jobs.length;
    if(first){setTab(model.jobs.length?"queue":"files");first=false;}
    const current=JSON.stringify([data.queue_paused,data.jobs]);
    if(current!==lastQueue){lastQueue=current;if(model.tab==="queue")renderJobs();}
  }catch(e){
    if(request!==refreshId) return;
    connect(false);$("warning").hidden=false;$("warning").textContent=e.message;
    $("settings-error").textContent=e.message;
    model.ready=false;fileSummary();
    if(!$("drives").hidden)showDrives();
  }
}
$("refresh").onclick=()=>action(refresh);
async function poll(){
  if(!busy&&!document.hidden) await refresh();
  setTimeout(poll,2500);
}
document.addEventListener("visibilitychange",()=>{if(csrf&&!document.hidden&&!busy) refresh();});
// settings.js starts polling only after the current account is known.
