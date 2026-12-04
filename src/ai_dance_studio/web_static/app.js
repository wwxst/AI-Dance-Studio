"use strict";
const $=id=>document.getElementById(id);
let token="",templates=[],running=false,busy=false,previewURL=null;
const phases={queued:"排队",preparing:"准备素材",submitting:"提交中",polling:"查询结果",downloading:"下载",rendering:"渲染",succeeded:"已完成",failed:"失败",cancelled:"已取消",render_paused:"渲染暂停",submission_unknown:"提交结果不明",result_unavailable:"远端结果不可用"};
function message(text){$("message").textContent=text;}
function query(path,params){return path+"?"+new URLSearchParams(params);}
async function request(path,body,blob=false){
  const opts=body===undefined?{}:{method:"POST",headers:{"X-Studio-Token":token},body};
  const r=await fetch(path,opts);
  if(!r.ok){let msg="请求失败 "+r.status;try{msg=(await r.json()).error||msg;}catch{}throw Error(msg);}
  return blob?r.blob():r.json();
}
function selected(){return templates.find(t=>t.key===$("template").value);}
function clearPreview(){if(previewURL)URL.revokeObjectURL(previewURL);previewURL=null;$("preview").hidden=true;$("preview").removeAttribute("src");$("placeholder").hidden=false;}
function templateInfo(){const t=selected();$("template-info").textContent=t?((t.mode==="single"?"单人":"三人复制")+" · v"+t.version+" · "+(t.music?"含配乐":"无配乐")+" · 草稿版本"):"暂无模板，请新建或导入。";}
async function refreshTemplates(preferred){
  const previous=preferred||$("template").value;
  const data=await request("/api/templates");templates=data.templates;
  $("template").replaceChildren();
  for(const t of templates){const o=document.createElement("option");o.value=t.key;o.textContent=t.name+" / "+t.key;$("template").append(o);}
  if(templates.some(t=>t.key===previous))$("template").value=previous;
  templateInfo();clearPreview();
  if(data.invalid_count)message("发现 "+data.invalid_count+" 个校验失败的模板版本，已隐藏。");
}
function button(label,fn){const b=document.createElement("button");b.className="secondary";b.textContent=label;b.onclick=()=>action(fn);return b;}
function showVideo(id){const uri=query("/api/result",{job:id});$("video").src=uri;$("download").href=uri;$("player").hidden=false;}
async function refreshJobs(){
 const {jobs}=await request("/api/jobs");const area=$("jobs");area.replaceChildren();
 if(!jobs.length){area.textContent="暂无任务。";return jobs;}
 for(const j of jobs){
   const row=document.createElement("div");row.className="job";
   const title=document.createElement("div"),strong=document.createElement("strong"),sub=document.createElement("small");
   strong.textContent=j.template_name;sub.textContent=j.id.slice(0,8)+" · "+new Date(j.created_at*1000).toLocaleString()+" · 模拟";
   title.append(strong,sub);
   const state=document.createElement("div");state.className="state";state.textContent=(phases[j.phase]||j.phase)+(j.cancel_requested?" · 已请求取消":"");
   if(j.error){const err=document.createElement("small");err.className="error";err.textContent=j.error;state.append(err);}
   const actions=document.createElement("div");actions.className="actions";
   if(j.phase==="succeeded")actions.append(button("预览",async()=>showVideo(j.id)));
   if(["queued","preparing","submitting","polling","downloading","rendering"].includes(j.phase)&&!j.cancel_requested)actions.append(button("取消",async()=>{await request(query("/api/cancel",{job:j.id}),"");await refreshJobs();}));
   if(j.phase==="render_paused"||(["downloading","rendering"].includes(j.phase)&&j.error))actions.append(button("本地重试",async()=>{await request(query("/api/retry",{job:j.id}),"");await refreshJobs();}));
   if(["submission_unknown","result_unavailable"].includes(j.phase))actions.append(button("核对模拟任务",async()=>{await request(query("/api/reconcile",{job:j.id}),"");await refreshJobs();}));
   row.append(title,state,actions);area.append(row);
 }
 return jobs;
}
function controls(){for(const id of ["compose","enqueue","import","tick","run","refresh"])$(id).disabled=busy||running;$("create").querySelector("button").disabled=busy||running;$("stop").disabled=!running;}
async function action(fn){if(busy||running)return;busy=true;controls();try{await fn();}catch(e){message(e.message);}finally{busy=false;controls();}}
function photo(){if(!selected())throw Error("请先选择模板");const f=$("photo").files[0];if(!f)throw Error("请选择人物照片");if(f.size>20*1024*1024)throw Error("照片超过20MB");return f;}
$("template").onchange=()=>{templateInfo();clearPreview();};$("photo").onchange=clearPreview;
$("compose").onclick=()=>action(async()=>{const f=photo();const key=$("template").value;message("正在生成构图预览…");const blob=await request(query("/api/preview",{template:key}),f,true);clearPreview();if(key!==$("template").value||f!==$("photo").files[0])return;previewURL=URL.createObjectURL(blob);$("preview").src=previewURL;$("preview").hidden=false;$("placeholder").hidden=true;message("构图完成（不是 AI 舞蹈）。");});
$("enqueue").onclick=()=>action(async()=>{const f=photo();await request(query("/api/enqueue",{template:$("template").value}),f);await refreshJobs();message("任务已创建，请执行一步或连续执行。");});
$("create").onsubmit=e=>{e.preventDefault();action(async()=>{const f=$("dance").files[0];if(!f)throw Error("请选择舞蹈视频");message("正在检查视频并保存不可变版本…");const data=await request(query("/api/create",{id:$("tid").value,name:$("tname").value,version:$("version").value,mode:$("composition").value,fit:$("fit").value,ext:f.name.split(".").pop().toLowerCase()}),f);await refreshTemplates(data.key);message("模板已保存为草稿版本。");});};
$("import").onclick=()=>action(async()=>{const f=$("zip").files[0];if(!f)throw Error("请选择模板 ZIP");message("正在检查模板包…");const data=await request("/api/import",f);await refreshTemplates(data.key);message("模板导入完成。");});
$("refresh").onclick=()=>action(async()=>{await refreshTemplates();await refreshJobs();message("已刷新。");});
$("tick").onclick=()=>action(async()=>{const data=await request("/api/tick","");await refreshJobs();message(data.job_id?"已执行一个调度步骤。":"当前没有可执行步骤。");});
$("run").onclick=async()=>{if(running||busy)return;running=true;controls();try{message("正在连续执行模拟队列…");while(running){const data=await request("/api/tick","");await refreshJobs();if(!data.job_id){message("当前无可执行步骤，队列已停止。");break;}}}catch(e){message(e.message);}finally{running=false;controls();}};
$("stop").onclick=()=>{running=false;message("已请求停止连续执行，正在执行的步骤不会被中断。");};
(async()=>{busy=true;controls();try{const session=await request("/api/session");token=session.token;await refreshTemplates();await refreshJobs();message("本地模拟服务已连接。");}catch(e){message(e.message);}finally{busy=false;controls();}})();
