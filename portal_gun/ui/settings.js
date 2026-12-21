"use strict";
let profile, initializing = false, editing = "";
const providers = {quark:"夸克网盘",uc:"UC 网盘",ali:"阿里云盘",xunlei:"迅雷云盘",baidu:"百度网盘"};

function setSession(data) {
  profile = data.user;
  csrf = data.csrf;
  model.folder = profile.folder;
  model.root = profile.root;
  $("who").textContent = profile.name;
  $("initial").textContent = profile.name[0].toUpperCase();
  $("role").textContent = profile.admin ? "站点管理员" : "普通用户";
  $("identity-badge").textContent = profile.name;
  $("members-tab").hidden = !profile.admin;
  $("profile-root").textContent = profile.root;
  $("default-folder").value = profile.folder;
  $("connections").value = profile.connections;
  $("connections").max = profile.max_connections;
  $("max-connections").textContent = "站点上限 " + profile.max_connections;
  $("cleanup").checked = profile.cleanup;
  updatePath();
}

async function startConsole() {
  try {
    const data = await api("auth/session");
    $("boot").hidden = true;
    if (!data.user) {
      initializing = data.setup;
      $("gate").hidden = false;
      if (initializing) {
        $("signin-title").textContent = "创建管理员";
        $("signin-help").textContent = "首位管理员将接管原有网盘凭据、文件和队列。用户名支持中文，密码至少 12 个字符。";
        $("signin-submit").textContent = "创建并进入下载站";
        $("signin-password").autocomplete = "new-password";
        $("signin-password").minLength = 12;
        $("confirm-field").hidden = false;
        $("signin-confirm").required = true;
        if (!setupKey) {
          $("signin-error").textContent = "请从 NAS 启动窗口打开完整的初始化链接。";
          $("signin-submit").disabled = true;
        }
      }
      $("signin-name").focus();
      return;
    }
    enter(data);
  } catch(e) {
    $("boot").hidden = false;
    $("boot").textContent = e.message + "。请确认已启动新版服务后刷新页面。";
  }
}

function enter(data) {
  setSession(data);
  $("signin").reset();
  $("gate").hidden = true;
  $("topbar").hidden = false;
  renderFiles();
  route();
  poll();
}

$("signin").onsubmit = async event => {
  event.preventDefault();
  const submit = $("signin-submit");
  submit.disabled = true;
  $("signin-error").textContent = "";
  try {
    const body = {name:$("signin-name").value.trim(), password:$("signin-password").value};
    if (initializing) {
      if (body.password !== $("signin-confirm").value) throw Error("两次输入的密码不一致");
      body.key = setupKey;
    }
    const result = await api(initializing ? "auth/setup" : "auth/login",body);
    setupKey = "";
    enter(result);
  } catch(e) {
    $("signin-error").textContent = e.message;
  } finally { submit.disabled = false; }
};

function route() {
  const open = location.pathname === "/settings";
  $("station").hidden = open;
  $("settings").hidden = !open;
  $("open-settings").setAttribute("aria-current",open?"page":"false");
  document.title = open ? "设置 · Portal Gun" : "Portal Gun · NAS 聚合下载站";
  if (open) selectSection(new URLSearchParams(location.search).get("view")==="drives"?"drives":"prefs");
  else $("change-password").reset();
  window.scrollTo(0,0);
}
for (const id of ["open-settings","home-link"]) $(id).onclick = event => {
  if (event.ctrlKey || event.metaKey || event.shiftKey) return;
  event.preventDefault();
  const path = $(id).pathname;
  if (path !== location.pathname) history.pushState(null,"",path);
  route();
};
window.addEventListener("popstate",()=>{ if (profile) route(); });
window.addEventListener("pageshow",e=>{ if(e.persisted) location.reload(); });

async function selectSection(view) {
  if(model.ready)$("settings-error").textContent = "";
  for (const item of $("sections").querySelectorAll("button")) {
    const current = item.dataset.view === view;
    $(item.dataset.view).hidden = !current;
    item.setAttribute("aria-current",current ? "page" : "false");
  }
  if (view !== "security") $("change-password").reset();
  if (view === "drives") showDrives();
  if (view === "members" && profile.admin) {
    try { showMembers(await api("users")); }
    catch(e) { $("settings-error").textContent = e.message; }
  }
}
for (const item of $("sections").querySelectorAll("button")) item.onclick=()=>{
  const view=item.dataset.view;
  history.replaceState(null,"",view==="drives"?"/settings?view=drives":"/settings");
  selectSection(view);
};

function settingRow(name,description,mark,kind="") {
  const row = element("div","setting-row"), info = element("div");
  info.append(element("strong","row-name",name),element("small","",description));
  row.append(element("span","drive-mark "+kind,mark),info);
  return row;
}
let previousDrives = "";
function showDrives() {
  const state = JSON.stringify([model.account, model.sources, model.ready]);
  if (state === previousDrives) return;
  previousDrives = state;
  $("drive-list").replaceChildren();
  for(const [kind,name] of Object.entries(providers)){
    const saved = kind === "quark" ? !!model.account : model.sources?.[kind]?.bound;
    const label = !model.ready ? "等待服务连接" : saved ? "已保存" : "未绑定";
    const row = settingRow(name,label,kind === "uc"?"UC":name[0],kind);
    if(saved) row.querySelector("small").classList.add("good");
    const manage = button(saved ? "管理" : "绑定",null,()=>showAccount(kind));
    manage.disabled = !model.ready;
    if(model.ready){
      const link=element("a","","网页登录 ↗");
      websiteLink(link,kind,true);
      row.append(link);
    }
    row.append(manage);
    $("drive-list").append(row);
  }
}

$("preferences").onsubmit=event=>{
  event.preventDefault();
  action(async()=>{
    const previous=profile.folder;
    profile=await api("settings",{folder:$("default-folder").value.trim(),
      connections:Number($("connections").value),cleanup:$("cleanup").checked});
    $("default-folder").value=profile.folder;
    if(previous!==profile.folder)useFolder(profile.folder);
    notify("下载偏好已保存");
  },$("save-settings"),"保存中…");
};
$("change-password").onsubmit=event=>{
  event.preventDefault();
  action(async()=>{
    const password=$("next-password").value;
    if (password!==$("repeat-password").value) throw Error("两次输入的密码不一致");
    const result=await api("auth/password",{current:$("current-password").value,password});
    csrf=result.csrf;
    $("change-password").reset();
    await refresh();
    notify("密码已更新，其他会话已退出");
  },$("save-password"),"更新中…");
};
$("logout").onclick=()=>action(async()=>{
  await api("auth/logout",{});
  location.replace("/");
},$("logout"),"退出中…");

function memberDialog(name="") {
  editing = name;
  $("member-form").reset();
  $("member-name").value = name;
  $("member-name").disabled = !!name;
  $("member-title").textContent = name ? "重置密码" : "添加用户";
  $("save-member").textContent = name ? "重置密码" : "创建用户";
  modal("member-dialog");
}
$("add-user").onclick=()=>memberDialog();
$("member-dialog").onclose=()=>$("member-form").reset();
$("member-form").onsubmit=event=>{
  event.preventDefault();
  const btn=$("save-member");
  action(async()=>{
    const password=$("member-password").value;
    const result=editing ? await api("users/"+encodeURIComponent(editing),{password}) :
      await api("users",{name:$("member-name").value.trim(),password});
    $("member-dialog").close();
    showMembers(result);
    notify(editing ? "已重置密码并注销该用户的会话" : "用户已创建");
  },btn,"保存中…");
};
function showMembers(data) {
  $("member-list").replaceChildren();
  for (const {name,admin,active} of data.users) {
    const row=settingRow(name, admin ? "管理员 · 当前账号" : active ? "普通用户" : "已停用",name[0].toUpperCase());
    if(!admin) {
      const label=active?"停用":"启用";
      const toggle=button(label,null,()=>{
        if(!confirm("确定"+label+"用户 "+name+"？")) return;
        action(async()=>{
          showMembers(await api("users/"+encodeURIComponent(name),{active:!active}));
          notify("已"+label+"用户 "+name);
        });
      });
      if(active) toggle.classList.add("danger");
      row.append(button("重置密码",null,()=>memberDialog(name)),toggle);
    }
    $("member-list").append(row);
  }
}
startConsole();
