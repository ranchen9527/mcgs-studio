"use strict";

window.createRealtimeWorkspace = function({read,api,refresh,acceptRevision,checkName,esc,notify,setStatus,uiScale,isComposing,createVariable}) {
  const $ = (selector, root=document) => root.querySelector(selector);
  const $$ = (selector, root=document) => [...root.querySelectorAll(selector)];
  const types = ["整数", "浮点数", "字符串", "组对象"];
  const alarmTypes = ["下下限","下限","上限","上上限","下偏差","上偏差","开关量","负跳变","正跳变","位＝","位OFF--＞ON","位ON--＞OFF","值=","值<>","值＞","值＞=","值＜","值＜="];
  const alarmChoices = type => [...(type === "整数" ? [6,7,8,9,10,11] : [0,1,2,3,4,5]),12,13,14,15,16,17];
  const alarm = () => ({type:12,enabled:true,group:0,level:1,value:0,trigger:0,release:0,text:""});
  const indexModes = {number:"数值索引", name:"字符串索引"};
  const partNames = {storage:"存盘属性",alarms:"报警属性",pointer:"指针设置"};
  const pageNames = {base:"基础属性",group:"组对象",...partNames};
  const isGroup = v => v.type === "组对象";
  const numeric = v => v.type === "整数" || v.type === "浮点数";
  const supports = (v,part) => part === "storage" ? isGroup(v) : part === "alarms" ? numeric(v) : !isGroup(v);
  const options = (values,chosen) => values.map(value => `<option${value===chosen?" selected":""}>${esc(value)}</option>`).join("");
  const equal = (a,b) => JSON.stringify(a)===JSON.stringify(b);
  const all = () => read().variables || [];
  const find = name => all().find(v=>v.name===name);
  const pointerMode = pointer => (find(pointer.index)?.type ?? (pointer.targets.length ? "整数" : "字符串")) === "字符串" ? "name" : "number";
  const inlineFields = {name:"名称",init:"初值",note:"注释"};
  const inlineValue = (v,field) => String((field==="note" ? v.note??v.desc : v[field])??"");
  const workarea = $("#vars-workarea");
  const rows = $("#vw-tbody");
  const grid = $("#vw-table");
  const search = $("#vw-search");
  const selected = new Set();
  let ids = {};
  let clipboard = [];
  let current = "", anchor = "";
  let sort = {key:"serial",descending:false};
  let draft, batchRevision, saving = false, updatingTable = false;

  const nativeId = name => Number.isInteger(ids[name]) ? ids[name] : null;
  const compareText = new Intl.Collator("zh-CN",{numeric:true}).compare;
  function visible(){
    const query=search.value.trim().toLowerCase();
    const listed=all().filter(v=>[v.name,v.type,v.note??v.desc].some(text=>String(text??"").toLowerCase().includes(query)));
    const {key,descending}=sort;
    const compare = key==="serial" ? (a,b)=>(nativeId(a.name)??Number.MAX_SAFE_INTEGER)-(nativeId(b.name)??Number.MAX_SAFE_INTEGER) :
      key==="type" ? (a,b)=>types.indexOf(a.type)-types.indexOf(b.type) :
      key==="hold" ? (a,b)=>Number(!!a.power_hold)-Number(!!b.power_hold) :
      key==="note" ? (a,b)=>compareText(a.note??a.desc??"",b.note??b.desc??"") : (a,b)=>compareText(a.name,b.name);
    return listed.sort((a,b)=>{
      if(key==="hold"&&isGroup(a)!==isGroup(b))return isGroup(a)?1:-1;
      return compare(a,b)*(descending?-1:1);
    });
  }
  function syncSelection(){
    for(const row of $$("[data-vname]",rows))row.classList.toggle("cur",selected.has(row.dataset.vname));
    $("#vw-selection").textContent=`已选 ${selected.size} 项`;
    $("#vw-delete").disabled=!selected.size;
    $("#vw-copy").disabled=!selected.size;
    $("#vw-paste").disabled=!clipboard.length;
  }
  function selectRow(name,{add=false,range=false}={}){
    if(range){
      const names=visible().map(v=>v.name), start=names.indexOf(anchor), end=names.indexOf(name);
      if(start>=0&&end>=0){
        if(!add)selected.clear();
        names.slice(Math.min(start,end),Math.max(start,end)+1).forEach(value=>selected.add(value));
        current=name;syncSelection();return;
      }
    }
    if(!add)selected.clear();
    if(add&&selected.has(name))selected.delete(name);else selected.add(name);
    current=anchor=name;syncSelection();
  }
  function replaceSelection(names){
    selected.clear();names.forEach(name=>selected.add(name));current=anchor=names[0]||"";
  }
  function revealSelection(){
    const row=$$('[data-vname]',rows).find(item=>item.dataset.vname===current);
    row?.scrollIntoView({block:"nearest",inline:"nearest"});
  }
  function storageSummary(save){
    const mode=Number(save?.save_flag);
    if(mode!==1&&mode!==2)return "不存盘";
    const period=Number(save.save_period??0)/10;
    const limited=Number(save.save_space_on??save.save_companion??0)!==0;
    const capacity=limited?`${Number(save.save_space??save.count_limit??2000)} ${mode===2?"KB":"MB"}`:"不限容量";
    return `<span>周期 ${period} 秒</span> <span>${capacity}</span>`;
  }
  function render(){
    if(workarea.classList.contains("hidden"))return;
    for(const name of selected)if(!find(name))selected.delete(name);
    const listed=visible();
    $("#vw-count").textContent=listed.length===all().length?`共 ${listed.length} 个对象`:`显示 ${listed.length} / ${all().length} 个对象`;
    const partCell=(v,part,content)=>supports(v,part)&&!(part==="alarms"&&v.pointer)?
      `<td class="vw-shortcut" tabindex="0" data-part="${part}" aria-label="配置${partNames[part]}">${content}</td>`:"<td></td>";
    const pencilIcon='<svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M2 11v3h3l7.3-7.3-3-3L2 11Zm8.35-8.35 3 3 .36-.36a1 1 0 0 0 0-1.42l-1.58-1.58a1 1 0 0 0-1.42 0l-.36.36Z"/></svg>';
    const editCell=(v,field)=>
      `<td data-inline-cell="${field}"><div class="vw-edit-cell"><span class="vw-cell-value ${field==="name"?"vw-name":""}">${esc(inlineValue(v,field))}</span><button type="button" class="vw-pencil" data-inline="${field}" aria-label="编辑 ${esc(v.name)} 的${inlineFields[field]}">${pencilIcon}</button></div></td>`;
    rows.innerHTML=listed.map(v=>{
      const alarmText=v.alarms?.length?`${v.alarms.length} 条`:"";
      const storageText=isGroup(v)?storageSummary(v.save):"";
      const pointerText=v.pointer?indexModes[pointerMode(v.pointer)]:"";
      return `<tr data-vname="${esc(v.name)}">
        <td class="vw-serial">${nativeId(v.name)??""}</td>
        ${editCell(v,"name")}
        <td class="vw-type-cell"><select class="vw-type-select" aria-label="${esc(v.name)} 的类型">${options(types,v.type)}</select></td>
        ${isGroup(v)?"<td></td>":editCell(v,"init")}${editCell(v,"note")}
        <td class="vw-hold-cell">${isGroup(v)?"":`<input type="checkbox" class="vw-hold" aria-label="${esc(v.name)} 掉电保持" ${v.power_hold?"checked":""}>`}</td>
        ${partCell(v,"alarms",alarmText)}${partCell(v,"storage",storageText)}${partCell(v,"pointer",pointerText)}
        </tr>`;
    }).join("")||'<tr><td colspan="9" class="hint">没有匹配的对象</td></tr>';
    for(const th of $$("th[data-sort]",grid)){
      const active=th.dataset.sort===sort.key;
      th.setAttribute("aria-sort",active?(sort.descending?"descending":"ascending"):"none");
      th.classList.toggle("sort-cur",active);
      $("[data-sort-arrow]",th).textContent=active?(sort.descending?"▼":"▲"):"";
    }
    syncSelection();
  }
  async function refreshIds(){
    const state=read();
    try{
      const result=await api("/api/variable_ids");
      const now=read();
      if(!result.ok||result.open_id!==now.openId||result.revision!==now.revision||now.openId!==state.openId||equal(ids,result.ids))return;
      ids=result.ids;
      if(document.activeElement?.matches(".vw-inline-edit,.vw-type-select,.vw-hold")) {
        for(const row of $$("[data-vname]",rows))$(".vw-serial",row).textContent=nativeId(row.dataset.vname)??"";
      } else render();
    }catch(_){ /* JSON editing can continue while the MCP cannot be read. */ }
  }
  function reset(){
    replaceSelection([]);ids={};clipboard=[];search.value="";
    sort={key:"serial",descending:false};
    if(editor.open)editor.close();
    if(batchDialog.open)batchDialog.close();
    if(deleteDialog.open)deleteDialog.close();
  }
  async function patch(operation,state=read()){
    if(saving)throw new Error("正在保存变量，请稍候");
    saving=true;
    setStatus("保存中…");
    try{
      const result=await api("/api/patch",{...operation,expect_revision:state.revision,expect_open_id:state.openId});
      if(!result.ok)throw new Error(result.error||"保存失败");
      acceptRevision(result.revision,state.openId);
      if(read().openId===state.openId) setStatus("已保存");
    }catch(error){
      if(read().openId===state.openId) setStatus("保存失败",true);
      throw error;
    }finally{saving=false;}
  }
  async function patchTable(operation,names){
    try{
      await patch(operation);
      if(names)replaceSelection(names);
      await refresh();
    }catch(error){notify(error.message,true);render();}
  }
  function nameError(name,type){
    return checkName(name)||(type==="组对象"&&new TextEncoder().encode(name).length>63?"组对象名称最长 21 个汉字或 63 个英文字母。":"");
  }
  function inlineEdit(row,v,field){
    if(saving||updatingTable)return;
    const cell=$(`[data-inline-cell="${field}"]`,row);
    if($("input",cell))return;
    const input=document.createElement("input"), state=read();
    const previous=inlineValue(v,field);
    input.className="vw-inline-edit";
    input.value=previous;input.setAttribute("aria-label",`变量${inlineFields[field]}`);
    if(field==="init"&&numeric(v))input.inputMode=v.type==="整数"?"numeric":"decimal";
    const original=[...cell.childNodes];
    cell.replaceChildren(input);
    let finished=false;
    const finish=async(canceled=false)=>{
      if(finished)return;finished=true;
      const value=field==="name"?input.value.trim():field==="init"&&numeric(v)?input.value.trim()||"0":input.value;
      // Keep the original cell available until the JSON update finishes.
      const changed=!canceled&&input.value!==previous&&value!==previous;
      if(changed)updatingTable=true;
      cell.replaceChildren(...original);
      if(!changed)return;
      try{
        if(field==="name"){
          const error=nameError(value,v.type);
          if(error)throw new Error(error);
          await patch({op:"rename_var",name:v.name,new_name:value},state);
          replaceSelection([value]);
        }else await patch({op:"edit_variable",name:v.name,value:{[field]:value}},state);
        await refresh();
      }catch(error){notify(error.message,true);render();}
      finally{updatingTable=false;}
    };
    input.onkeydown=e=>{
      if(isComposing()||e.isComposing||e.keyCode===229)return;
      if(e.key==="Escape"||e.key==="Enter"){e.preventDefault();finish(e.key==="Escape");}
    };
    input.onblur=()=>finish();
    input.focus();input.select();
  }
  function nextName(name){
    const match=(name||"").match(/^(.*?)(\d+)$/);
    const stem=match?.[1]||name||"Data";
    const names=new Set(all().map(v=>v.name));
    let index=match?BigInt(match[2])+1n:1n;
    let candidate;
    do{candidate=stem+String(index++).padStart(match?.[2].length||0,"0");}while(names.has(candidate));
    return candidate;
  }
  function exportableFields(v){
    const fields=["name","type","init","note","unit","power_hold","members","save","pointer","alarms"];
    const copy=Object.fromEntries(fields.filter(key=>Object.hasOwn(v,key)).map(key=>[key,structuredClone(v[key])]));
    if(!Object.hasOwn(copy,"note")&&v.desc!=null)copy.note=v.desc;
    if(isGroup(v)&&v.save)copy.save=savePayload(draftValue(v).storage);
    return copy;
  }
  function copyVariables(){
    const listed=visible().filter(v=>selected.has(v.name));
    const shown=new Set(listed.map(v=>v.name));
    clipboard=[...listed,...all().filter(v=>selected.has(v.name)&&!shown.has(v.name))].map(exportableFields);
    $("#vw-paste").disabled=!clipboard.length;
    if(clipboard.length)notify(`已复制 ${clipboard.length} 个对象`);
  }
  async function pasteVariables(){
    if(!clipboard.length||saving)return;
    const names=new Set(all().map(v=>v.name));
    const copies=clipboard.map(item=>{
      const stem=item.name.replace(/_复件\d+$/,"");
      let name=item.name,index=1;
      while(names.has(name)){
        const suffix=`_复件${index++}`;
        let prefix=stem;
        if(isGroup(item))while(new TextEncoder().encode(prefix+suffix).length>63)prefix=prefix.slice(0,-1);
        name=prefix+suffix;
      }
      names.add(name);return {...structuredClone(item),name};
    });
    try{
      await patch({op:"add_variables",variables:copies,after:current});
      search.value="";replaceSelection(copies.map(v=>v.name));await refresh();
      revealSelection();
      notify(`已粘贴 ${copies.length} 个对象`);
    }catch(error){notify(error.message,true);}
  }

  const editor = $("#vw-editor"), tabs = $("#vw-editor-tabs"), body = $("#vw-editor-body"), error = $("#vw-editor-error");
  function setError(box,message){box.textContent=message;box.hidden=!message;}
  function field(label,input){return `<label class="field"><span>${label}</span>${input}</label>`;}
  function updateTabs(active=draft.tab){
    const pages=["base"];
    if(isGroup(draft.value))pages.push("group");
    else if(draft.enabled.pointer)pages.push("pointer");
    else if(numeric(draft.value))pages.push("alarms");
    draft.tab=pages.includes(active)?active:"base";
    tabs.innerHTML=pages.map(page=>`<button type="button" class="editor-tab" id="tab-${page}" role="tab" data-tab="${page}" aria-controls="pane-${page}" aria-selected="${page===draft.tab}" tabindex="${page===draft.tab?0:-1}">${pageNames[page]}</button>`).join("");
    for(const pane of $$("[data-pane]",body)) pane.hidden=pane.dataset.pane!==draft.tab;
  }
  function activateTab(part,focus=false){
    updateTabs(part);
    body.scrollTop=0;
    if(focus) $(`[data-tab="${draft.tab}"]`,tabs)?.focus();
  }
  tabs.onclick = e=>{if(e.target.dataset.tab)activateTab(e.target.dataset.tab,true);};
  tabs.onkeydown = e=>{
    const keys=["ArrowLeft","ArrowRight","Home","End"];
    if(!keys.includes(e.key))return;
    const buttons=$$("[data-tab]",tabs), current=buttons.indexOf(e.target);
    if(current<0)return;
    e.preventDefault();
    const target=e.key==="Home"?0:e.key==="End"?buttons.length-1:(current+(e.key==="ArrowRight"?1:-1)+buttons.length)%buttons.length;
    activateTab(buttons[target].dataset.tab,true);
  };
  async function queryReferences(names,state){
    const result=await api("/api/variable_references",{names});
    const now=read();
    if(!result.ok)throw new Error(result.error);
    if(result.open_id!==state.openId||result.revision!==state.revision||
       now.openId!==state.openId||now.revision!==state.revision){
      throw new Error("工程已更新，请重新打开后查看。");
    }
    return result.references;
  }
  async function renderReferences(box,item,state){
    box.textContent="正在读取引用…";
    try{
      const references=await queryReferences([item.name],state);
      if(!references.length){box.textContent="暂无引用";return;}
      box.classList.remove("muted");
      box.innerHTML=`<ul class="vw-reference-rows">${references.map(({location,usage})=>
        `<li><span>${esc(location)}</span><span class="muted">${esc(usage)}</span></li>`).join("")}</ul>`;
    }catch(err){box.textContent=err.message;}
  }
  function drawEditor(){
    const v=draft.value, group=isGroup(v);
    const parts=group?["group"]:["alarms","pointer"].filter(part=>supports(v,part));
    $("#vw-editor-title").textContent = draft.original ? "变量属性" : "新增对象";
    $("#vw-editor-context").textContent = draft.original ? `${draft.original.name}${nativeId(draft.original.name) == null ? "" : ` · 序号 ${nativeId(draft.original.name)}`}` : "";
    $("#vw-editor-save").textContent = draft.original ? "保存" : "创建";
    $("#vw-editor-delete").hidden = !draft.original;
    body.innerHTML = `<section id="pane-base" data-pane="base" role="tabpanel" aria-labelledby="tab-base"><div class="base">
      <div class="base-fields">
        ${field("变量名称",`<input id="edit-name" value="${esc(v.name)}" required>`)}
        ${field("初值",`<input id="edit-initial" value="${group?"":esc(v.init)}" ${group?"disabled":""}>`)}
        <label class="config-choice"><input type="checkbox" id="edit-hold" ${!group&&v.power_hold?"checked":""} ${group?"disabled":""}> 变化时保存初值（掉电保持）</label>
        <label class="config-choice"><input type="checkbox" data-enable="pointer" ${draft.enabled.pointer?"checked":""}> 指针化</label>
      </div>
      <div class="field"><span id="type-label">变量类型</span><div class="type-choices" role="radiogroup" aria-labelledby="type-label">
        ${types.map(type=>`<label class="type-choice"><input type="radio" name="edit-type" value="${type}" ${v.type===type?"checked":""}><span>${type}</span></label>`).join("")}
      </div></div>
      <label class="field"><span>注释</span><input id="edit-note" value="${esc(v.note)}"></label>
    </div>
    <section class="vw-reference-section" aria-labelledby="vw-reference-title">
      <h3 id="vw-reference-title">变量引用</h3><div class="muted" id="vw-references" aria-live="polite">暂无引用</div>
    </section></section>${parts.map(part=>`<section class="config-body" id="pane-${part}" data-pane="${part}" role="tabpanel" aria-labelledby="tab-${part}" hidden></section>`).join("")}`;
    $("#edit-name").oninput=e=>{v.name=e.target.value;};
    $("#edit-note").oninput=e=>{v.note=e.target.value;};
    $("#edit-initial").oninput=e=>{v.init=e.target.value;};
    $("#edit-hold").onchange=e=>{v.power_hold=e.target.checked;};
    for(const radio of $$('[name="edit-type"]',body)) radio.onchange=()=>{
      if(radio.checked){v.type=radio.value;updateConfigType();}
    };
    $("[data-enable=pointer]",body).onchange=e=>{
      draft.enabled.pointer=e.target.checked;
      drawPart("alarms");drawPart("pointer");updateTabs();updatePartControls();
    };
    for(const part of parts)drawPart(part);
    updateTabs();
    updatePartControls();
    if(draft.original)renderReferences($("#vw-references",body),draft.original,draft.state);
  }
  function updateConfigType(){
    if(isGroup(draft.value))draft.enabled.pointer=false;
    drawEditor();
    $('[name="edit-type"]:checked',body).focus({preventScroll:true});
  }
  function updatePartControls(){
    const {value,enabled}=draft;
    const pointer=$("[data-enable=pointer]",body);
    const blockedByAlarms=numeric(value)&&!enabled.pointer&&!!value.alarms?.length;
    pointer.disabled=isGroup(value)||blockedByAlarms;
    pointer.parentElement.title=blockedByAlarms?"清空报警后可启用":"";
  }
  function drawPart(part){
    const box=$(`[data-pane="${part}"]`,body);
    if(!box)return;
    if(part==="group"){
      box.innerHTML='<section class="vw-group-storage"><h3>存盘属性</h3><div data-group-storage></div></section><section data-group-members></section>';
      drawStorage($("[data-group-storage]",box));
      drawMembers($("[data-group-members]",box));
      return;
    }
    if((part==="pointer")!==draft.enabled.pointer){box.replaceChildren();return;}
    if(part==="alarms")drawAlarms(box);
    else drawPointer(box);
  }
  const scalarTypes = types.slice(0,3);
  function referenceError(name,allowed){
    const item=find(name);
    if(!name)return "";
    if(!item)return checkName(name)||`变量「${name}」不存在。`;
    if(!allowed.includes(item.type))return `「${name}」是${item.type}，此处需要${allowed.join("或")}变量。`;
    if(name===draft.original?.name)return "指针不能引用自身。";
    return "";
  }
  function referenceTip(box,message,create){
    box.replaceChildren();
    if(message){
      const hint=document.createElement("span");
      hint.textContent=message;
      box.append(hint," ");
    }
    if(create){
      const button=document.createElement("button");
      button.type="button";
      button.className="button";
      button.textContent="新建变量";
      button.onclick=create;
      box.append(button);
    }
  }
  async function createDraftReference(name,allowed,accept){
    const active=draft;
    const created=await createVariable({name,allowed,state:active.state,reservedName:active.value.name.trim()});
    if(!created||draft!==active||!editor.open)return;
    active.state={...active.state,revision:created.revision};
    setError(error,"");
    accept(created.name);
  }
  function drawMembers(box){
    const group=draft.value, members=group.members ||= [];
    box.innerHTML=`<div class="panel-pair">
      <section class="panel"><header class="panel-head"><h3>可选变量</h3></header>
        <div class="panel-inset member-controls"><input type="search" id="member-search" placeholder="搜索变量名称或类型" aria-label="搜索组成员候选"></div>
        <div class="member-list" id="member-candidates"></div><div class="panel-inset muted" id="member-reference" aria-live="polite"></div>
      </section>
      <section class="panel"><header class="panel-head"><h3>已选成员 <span class="muted count" id="member-count"></span></h3></header>
        <div class="panel-inset member-controls muted">拖动排序，也可用上移和下移按钮</div>
        <div class="member-list" id="member-order"></div>
      </section>
    </div>`;
    const search=$("#member-search",box), available=$("#member-candidates",box), order=$("#member-order",box);
    const drawCandidates=()=>{
      const query=search.value.trim().toLowerCase();
      const candidates=all().filter(item=>!isGroup(item));
      available.innerHTML=candidates.filter(item=>[item.name,item.type].some(value=>value.toLowerCase().includes(query))).map(item=>`
        <label class="member-option"><input type="checkbox" data-member="${esc(item.name)}" ${members.includes(item.name)?"checked":""}>
          <span class="member-name" title="${esc(item.name)}">${esc(item.name)}</span><span class="muted">${esc(item.type)}</span>
        </label>`).join("")||'<p class="muted">没有匹配的变量</p>';
      const name=search.value.trim(), existing=find(name);
      referenceTip($("#member-reference",box),existing?referenceError(name,scalarTypes):name?referenceError(name,scalarTypes):"",
        !existing&&(!name||!checkName(name))?()=>createDraftReference(name,scalarTypes,created=>{
          members.push(created);search.value="";drawCandidates();drawOrder();
        }):null);
    };
    const drawOrder=()=>{
      $("#member-count",box).textContent=`${members.length} 个`;
      order.innerHTML=members.map((name,i)=>`<div class="order-row" data-order="${i}" draggable="true">
        <span class="order-index">${i+1}</span><span class="member-name" title="${esc(name)}">${esc(name)}</span>
        <button type="button" class="button icon-button" data-member-move="up" aria-label="上移 ${esc(name)}" ${i===0?"disabled":""}>↑</button>
        <button type="button" class="button icon-button" data-member-move="down" aria-label="下移 ${esc(name)}" ${i===members.length-1?"disabled":""}>↓</button>
        <button type="button" class="button icon-button" data-member-move="remove" aria-label="移除 ${esc(name)}">×</button>
      </div>`).join("")||'<p class="muted">从左侧选择组成员</p>';
    };
    const move=(from,to)=>{
      if(from===to||to<0||to>=members.length)return;
      const [name]=members.splice(from,1);
      members.splice(to,0,name);
      drawOrder();
    };
    search.oninput=drawCandidates;
    available.onchange=e=>{
      const name=e.target.dataset.member;
      if(!name)return;
      if(e.target.checked)members.push(name);
      else members.splice(members.indexOf(name),1);
      drawOrder();
    };
    order.onclick=e=>{
      const action=e.target.dataset.memberMove;
      if(!action)return;
      const i=Number(e.target.closest("[data-order]").dataset.order);
      if(action==="remove"){members.splice(i,1);drawOrder();drawCandidates();return;}
      const next=i+(action==="up"?-1:1);
      move(i,next);
      $(`[data-order="${next}"] [data-member-move="${action}"]:not(:disabled)`,order)?.focus({preventScroll:true});
    };
    let dragging=null;
    order.ondragstart=e=>{
      const row=e.target.closest("[data-order]");
      if(!row)return;
      dragging=Number(row.dataset.order);
      e.dataTransfer.setData("text/plain",members[dragging]);
      e.dataTransfer.effectAllowed="move";
    };
    order.ondragover=e=>{
      if(dragging===null)return;
      e.preventDefault();
      const target=e.target.closest("[data-order]");
      for(const row of $$("[data-order]",order))row.classList.toggle("drag-over",row===target);
    };
    order.ondragend=()=>{dragging=null;for(const row of $$(".drag-over",order))row.classList.remove("drag-over");};
    order.ondrop=e=>{
      const row=e.target.closest("[data-order]");
      if(dragging===null||!row)return;
      e.preventDefault();
      const from=dragging;dragging=null;
      for(const marked of $$(".drag-over",order))marked.classList.remove("drag-over");
      move(from,Number(row.dataset.order));
    };
    drawCandidates();drawOrder();
  }
  function drawStorage(box){
    const value=draft.value.storage ||= {mode:"off",period:0,limited:false,space:2000};
    box.innerHTML = `<div class="param-grid vw-storage-grid">
      ${field("存盘方式",`<select id="storage-mode"><option value="off">不存盘</option><option value="disk">定时存磁盘</option><option value="memory">定时存内存</option></select>`)}
      ${field("存盘周期",`<span class="inline-field"><input type="number" id="storage-period" value="${esc(value.period)}" min="0" required><span class="muted">× 0.1 秒</span></span>`)}
      <div class="field storage-limit"><span>存储限制</span><label class="check"><input type="checkbox" id="storage-limited" ${value.limited?"checked":""}> 限制容量</label></div>
      ${field("存储空间",`<span class="inline-field"><input type="number" id="storage-space" value="${esc(value.space)}" required><span class="muted" id="storage-unit"></span></span>`)}
    </div>`;
    const mode=$("#storage-mode",box),limit=$("#storage-limited",box),space=$("#storage-space",box),period=$("#storage-period",box);
    const sync=()=>{
      const off=value.mode==="off", memory=value.mode==="memory";
      period.disabled=limit.disabled=off;
      space.disabled=off||!value.limited;space.min=memory?256:0;space.max=memory?1024:2000;
      period.closest(".field").hidden=off;
      limit.closest(".storage-limit").hidden=off;
      space.closest(".field").hidden=space.disabled;
      $("#storage-unit",box).textContent=memory?"KB":"MB";
    };
    mode.value=value.mode;
    mode.onchange=()=>{value.mode=mode.value;sync();};
    limit.onchange=()=>{value.limited=limit.checked;sync();};
    space.oninput=()=>{value.space=space.value;};
    period.oninput=e=>{value.period=e.target.value;};
    sync();
  }
  function drawAlarms(box){
    const rules=draft.value.alarms ||= [];
    const choices=alarmChoices(draft.value.type);
    const isBit=type=>[9,10,11].includes(type);
    const allBit=rules.length>0&&rules.every(rule=>isBit(rule.type));
    const valueLabel=allBit?"指定位":"报警值", triggerLabel=allBit?"指定值":"触发误差";
    const numberInput=(rule,key,label,attrs="")=>`<input type="number" data-rule="${key}" aria-label="${label}" value="${esc(rule[key])}" ${attrs}>`;
    const numberCell=(rule,key,label,attrs="")=>`<td>${numberInput(rule,key,label,attrs)}</td>`;
    const bitCell=(label,control)=>`<td><label>${allBit?"":`<span class="alarm-meaning">${label}</span>`}${control}</label></td>`;
    const conditionCells=rule=>isBit(rule.type)?
      bitCell("指定位",numberInput(rule,"value","指定位",'min="0" max="31" step="1" required'))+
      bitCell("指定值",`<select data-rule="trigger" aria-label="指定值"><option value="0" ${rule.trigger===0?"selected":""}>0</option><option value="1" ${rule.trigger===1?"selected":""}>1</option></select>`):
      numberCell(rule,"value","报警值",'step="any" required')+numberCell(rule,"trigger","触发误差",'step="any" required');
    box.innerHTML=`<div class="section-tools"><strong class="count">${rules.length} 条报警</strong><button type="button" class="button small" id="alarm-add">添加报警</button></div>
      <div class="alarm-wrap"><table class="alarm-table"><colgroup><col style="width:30px"><col style="width:44px"><col style="width:140px"><col style="width:84px"><col style="width:84px"><col style="width:84px"><col style="width:80px"><col style="width:80px"><col><col style="width:39px"></colgroup>
      <thead><tr><th>#</th><th>启用</th><th>类型</th><th>${valueLabel}</th><th>${triggerLabel}</th><th>解除误差</th><th>报警分组</th><th>报警级别</th><th>报警描述</th><th></th></tr></thead>
      <tbody>${rules.map((rule,i)=>`<tr data-rule-index="${i}"><td class="count">${i+1}</td><td><input type="checkbox" data-rule="enabled" aria-label="启用第 ${i+1} 条报警" ${rule.enabled?"checked":""}></td>
        <td><select data-rule="type" aria-label="报警类型" required>${choices.includes(rule.type)?"":draft.original?.type===draft.value.type ? `<option value="${rule.type}" selected disabled>${esc(alarmTypes[rule.type])}（已有）</option>` : '<option value="" selected disabled>选择类型</option>'}${choices.map(k=>`<option value="${k}" ${k===rule.type?"selected":""}>${esc(alarmTypes[k])}</option>`).join("")}</select></td>
        ${conditionCells(rule)}${numberCell(rule,"release","解除误差",rule.type===9?'min="0" max="1" step="1" required':'step="any" required')}
        ${numberCell(rule,"group","报警分组",'min="0" max="255" required')}${numberCell(rule,"level","报警级别",'min="0" max="100" required')}
        <td><input data-rule="text" aria-label="报警描述" value="${esc(rule.text)}"></td><td><button class="button icon-button" type="button" data-alarm-remove="${i}" aria-label="移除第 ${i+1} 条">×</button></td></tr>`).join("")}</tbody></table></div>`;
    const wrap=$(".alarm-wrap",box);
    $("#alarm-add",box).onclick=()=>{rules.push(alarm());drawAlarms(box);const updated=$(".alarm-wrap",box);updated.scrollTop=updated.scrollHeight;$("tbody tr:last-child select",box)?.focus();};
    wrap.oninput=e=>{
      const key=e.target.dataset.rule, row=e.target.closest("[data-rule-index]");
      if (!key||!row)return;
      const i=Number(row.dataset.ruleIndex), rule=rules[i];
      rule[key]=e.target.type==="checkbox"?e.target.checked:key==="text"?e.target.value:Number(e.target.value);
      if(key!=="type")return;
      if(isBit(rule.type)){
        if(!Number.isInteger(rule.value)||rule.value<0||rule.value>31)rule.value=0;
        if(![0,1].includes(rule.trigger))rule.trigger=0;
        if(rule.type===9&&![0,1].includes(rule.release))rule.release=0;
      }
      const scroll=wrap.scrollTop;
      drawAlarms(box);
      $(".alarm-wrap",box).scrollTop=scroll;
      $(`[data-rule-index="${i}"] [data-rule="type"]`,box)?.focus({preventScroll:true});
    };
    updatePartControls();
    wrap.onclick=e=>{if(e.target.dataset.alarmRemove!=null){const scroll=wrap.scrollTop;rules.splice(Number(e.target.dataset.alarmRemove),1);drawAlarms(box);$(".alarm-wrap",box).scrollTop=scroll;}};
  }
  function drawPointer(box){
    const v=draft.value, pointer=v.pointer ||= {mode:"number",index:"",targets:[""]};
    const indexTypes=pointer.mode==="name"?["字符串"]:["整数","浮点数"];
    const eligible=all().filter(item=>item.name!==draft.original?.name);
    const indexVars=eligible.filter(item=>indexTypes.includes(item.type)).map(item=>item.name);
    const targets=eligible.filter(item=>item.type===v.type);
    const choices=Object.entries(indexModes).map(([key,label])=>
      `<label class="type-choice"><input type="radio" name="pointer-mode" value="${key}" ${key===pointer.mode?"checked":""}><span>${label}</span></label>`).join("");
    box.innerHTML=`<div class="two-fields">
      <div class="field"><span id="pointer-mode-label">索引方式</span><div class="type-choices pointer-modes" role="radiogroup" aria-labelledby="pointer-mode-label">${choices}</div></div>
      ${field("索引变量",`<input id="pointer-index" list="index-names" value="${esc(pointer.index)}" autocomplete="off"><datalist id="index-names">${options(indexVars,pointer.index)}</datalist>`)}
    </div><div id="pointer-index-reference" class="muted" aria-live="polite"></div>${pointer.mode==="name"?"":`<div class="panel-pair pointer-grid">
      <section class="panel"><header class="panel-head"><h3>索引表</h3><div class="count-stepper"><button type="button" class="button icon-button" id="pointer-minus" aria-label="减少分段点">−</button><span class="count" id="pointer-count"></span><button type="button" class="button icon-button" id="pointer-plus" aria-label="增加分段点">+</button></div></header>
        <div class="panel-inset"><div class="pointer-list" id="pointer-rows"></div><datalist id="target-names">${targets.map(item=>`<option value="${esc(item.name)}">`).join("")}</datalist></div>
      </section>
      <section class="panel"><header class="panel-head"><label for="pointer-text"><strong>文本编辑</strong></label><span class="muted">每行对应一个索引点</span></header>
        <div class="panel-inset"><textarea id="pointer-text" spellcheck="false" aria-label="引用对象文本表"></textarea></div>
      </section>
    </div><div id="pointer-target-reference" class="muted" aria-live="polite"></div>`}`;
    for(const radio of $$('[name="pointer-mode"]',box))radio.onchange=()=>{
      if(!radio.checked)return;
      draft.pointerIndexes[pointer.mode]=pointer.index;
      pointer.mode=radio.value;
      pointer.index=draft.pointerIndexes[pointer.mode]||"";
      drawPointer(box);
      $('[name="pointer-mode"]:checked',box)?.focus({preventScroll:true});
    };
    const index=$("#pointer-index",box);
    const updateIndex=()=>{
      const name=pointer.index.trim();
      referenceTip($("#pointer-index-reference",box),referenceError(name,indexTypes),
        !find(name)&&(!name||!checkName(name))?()=>createDraftReference(name,indexTypes,created=>{
          pointer.index=created;drawPointer(box);
        }):null);
    };
    index.oninput=index.onchange=()=>{
      const value=index.value.trim();
      if(pointer.index===value)return;
      pointer.index=value;
      updateIndex();
    };
    updateIndex();
    if (pointer.mode==="name")return;
    const list=$("#pointer-rows",box),text=$("#pointer-text",box);
    const syncText=()=>{text.value=pointer.targets.join("\n");};
    const updateTargets=()=>{
      const allowed=[v.type];
      const issues=pointer.targets.map((value,i)=>{
        const name=value.trim(), message=referenceError(name,allowed);
        return {i,name,message};
      }).filter(item=>item.message);
      const creatable=issues.find(({name})=>!find(name)&&!checkName(name));
      const empty=pointer.targets.findIndex(value=>!value.trim());
      const proposed=creatable??(!targets.length&&empty>=0?{i:empty,name:""}:null);
      const first=creatable??issues[0];
      const message=first?`索引点 ${first.i}：${first.message}${issues.length>1?` 另有 ${issues.length-1} 个索引点需检查。`:""}`:"";
      referenceTip($("#pointer-target-reference",box),message,proposed?()=>createDraftReference(proposed.name,allowed,created=>{
        pointer.targets[proposed.i]=created;drawPointer(box);
      }):null);
    };
    const renderRows=()=>{
      list.innerHTML=pointer.targets.map((name,i)=>`<div class="segment"><span class="count">${i}</span><input list="target-names" data-slot="${i}" aria-label="索引点 ${i}" value="${esc(name)}"><button type="button" class="button icon-button" data-slot-remove="${i}" aria-label="移除索引点 ${i}">×</button></div>`).join("");
      $("#pointer-count",box).textContent=`${pointer.targets.length} 点`;
      $(".pointer-grid",box).style.setProperty("--pointer-list-height",`${Math.max(72,pointer.targets.length*36-6)}px`);
      $("#pointer-minus",box).disabled=!pointer.targets.length;
      updateTargets();
    };
    list.oninput=e=>{if(e.target.dataset.slot!=null){pointer.targets[Number(e.target.dataset.slot)]=e.target.value;syncText();updateTargets();}};
    list.onclick=e=>{if(e.target.dataset.slotRemove!=null){pointer.targets.splice(Number(e.target.dataset.slotRemove),1);renderRows();syncText();}};
    text.oninput=()=>{pointer.targets=text.value===""?[]:text.value.split(/\r?\n/).map(name=>name.trim());renderRows();};
    $("#pointer-plus",box).onclick=()=>{pointer.targets.push("");renderRows();syncText();$(".segment:last-child input",list)?.focus();};
    $("#pointer-minus",box).onclick=()=>{pointer.targets.pop();renderRows();syncText();};
    renderRows();syncText();
  }

  function draftValue(item){
    if(!item)return {name:nextName(find(current)?.name),type:"浮点数",init:"0",note:"",power_hold:false};
    const v=structuredClone(item);
    v.note=item.note??item.desc??"";
    v.init=String(item.init??(numeric(item)?"0":""));
    v.power_hold=!!item.power_hold;
    if(item.pointer)v.pointer.mode=pointerMode(item.pointer);
    if(isGroup(item)){
      const save=item.save||{};
      v.storage={mode:["off","disk","memory"][Number(save.save_flag??0)]||"off",
        period:save.save_period??0,limited:!!Number(save.save_space_on??save.save_companion??0),
        space:save.save_space??save.count_limit??2000};
    }
    return v;
  }
  function openEditor(item,part,requestedType){
    const value=draftValue(item), enabled={pointer:!!value.pointer};
    if(isGroup(value)&&part==="storage")part="group";
    const direct=part==="group"||part==="pointer"&&enabled.pointer||part==="alarms"&&numeric(value)&&!enabled.pointer;
    draft={original:item,value,enabled,tab:direct?part:"base",state:read(),after:current,pointerIndexes:{}};
    setError(error,"");drawEditor();
    if(requestedType){value.type=requestedType;updateConfigType();}
    if(!editor.open)editor.showModal();
    body.scrollTop=0;
    if(part&&draft.tab===part)$(`[data-tab="${part}"]`,tabs)?.focus();
    else if(part==="pointer"&&!$("[data-enable=pointer]",body).disabled)$("[data-enable=pointer]",body).focus({preventScroll:true});
    else $("#edit-name").select();
  }
  function editedValues(){
    const {value:v,original,enabled}=draft;
    const baseline=draftValue(original);
    const result={};
    const assign=(key,newValue,oldValue)=>{if(!original||!equal(newValue,oldValue))result[key]=newValue;};
    assign("name",v.name.trim(),baseline.name);
    assign("type",v.type,baseline.type);
    assign("note",v.note,baseline.note);
    if(isGroup(v)){
      assign("members",v.members||[],baseline.members||[]);
      assign("save",savePayload(v.storage),baseline.storage?savePayload(baseline.storage):null);
    }else{
      const initial=numeric(v)?v.init.trim()||"0":v.init;
      assign("init",initial,baseline.init);
      assign("power_hold",v.power_hold,baseline.power_hold);
      const pointer=enabled.pointer?{index:v.pointer.index,targets:v.pointer.mode==="name"?[]:v.pointer.targets.map(name=>name.trim())}:null;
      if(pointer||original?.pointer)assign("pointer",pointer,original?.pointer??null);
      if(numeric(v))assign("alarms",enabled.pointer?[]:v.alarms??[],original?.alarms??[]);
    }
    return result;
  }
  function savePayload(save){
    return {save_flag:{off:0,disk:1,memory:2}[save.mode],save_period:Number(save.period),
      save_space_on:Number(save.limited),save_space:Number(save.space)};
  }
  $("#vw-editor-form").onsubmit=async e=>{
    e.preventDefault();
    if(saving)return;
    setError(error,"");
    const invalid=[...e.currentTarget.elements].find(input=>input.willValidate&&!input.validity.valid);
    if(invalid){activateTab(invalid.closest("[data-pane]")?.dataset.pane);invalid.reportValidity();return;}
    const name=draft.value.name.trim();
    const badName=name!==draft.original?.name||draft.value.type!==draft.original?.type?nameError(name,draft.value.type):"";
    if(badName){activateTab("base");setError(error,badName);return;}
    const values=editedValues();
    if(values.pointer){
      const v=draft.value, pointer=v.pointer;
      const number=pointer.mode==="number";
      const reason=!pointer.index?"请填写索引变量。":referenceError(pointer.index,number?["整数","浮点数"]:["字符串"]);
      const targets=number&&(!pointer.targets.length||pointer.targets.some(name=>!name.trim()||referenceError(name.trim(),[v.type])));
      if(reason||targets){
        activateTab("pointer");setError(error,reason||"请检查每个索引点的引用对象。");return;
      }
    }
    const op=draft.original?{op:"edit_variable",name:draft.original.name,value:values}:
      {op:"add_variables",variables:[values],after:draft.after};
    const submit=$("#vw-editor-save");
    submit.disabled=true;
    try{
      if(!draft.original||Object.keys(values).length)await patch(op,draft.state);
      if(!draft.original)search.value="";
      editor.close();replaceSelection([name]);await refresh();revealSelection();
    }catch(err){setError(error,err.message);}
    finally{submit.disabled=false;}
  };
  const deleteDialog=$("#vw-delete-dialog"), deleteForm=$("#vw-delete-form"), deleteError=$("#vw-delete-error");
  const deleteSubmit=$('button[type="submit"]',deleteForm);
  let pendingDelete;
  async function confirmDelete(names,state=read(),inEditor=false){
    if(!names.length||saving||updatingTable||deleteDialog.open)return;
    const request={names,state,inEditor};
    pendingDelete=request;
    $("#vw-delete-message").textContent=`删除所选的 ${names.length} 个变量？`;
    $("#vw-delete-names").innerHTML=names.map(name=>`<li>${esc(name)}</li>`).join("");
    setError(deleteError,"");
    deleteSubmit.disabled=true;
    deleteDialog.showModal();
    try{
      const refs=await queryReferences(names,state);
      if(pendingDelete!==request||!deleteDialog.open)return;
      const locations=[...new Set(refs.filter(ref=>!names.includes(ref.owner)).map(ref=>ref.location))];
      if(locations.length){
        setError(deleteError,"请先解除以下位置的引用："+locations.slice(0,5).join("、")+
          (locations.length>5?` 等 ${locations.length} 处`:""));
      }else deleteSubmit.disabled=false;
    }catch(err){
      if(pendingDelete===request&&deleteDialog.open)setError(deleteError,err.message);
    }
  }
  $("#vw-delete").onclick=()=>confirmDelete([...selected]);
  $("#vw-editor-delete").onclick=()=>confirmDelete([draft.original.name],draft.state,true);
  deleteForm.onsubmit=async e=>{
    e.preventDefault();
    if(saving||deleteSubmit.disabled)return;
    const {names,state,inEditor}=pendingDelete;
    deleteSubmit.disabled=true;
    try{
      await patch({op:"delete_variables",names},state);
      deleteDialog.close();
      if(inEditor)editor.close();
      replaceSelection([]);await refresh();notify(`已删除 ${names.length} 个变量`);
    }catch(err){setError(deleteError,err.message);deleteSubmit.disabled=false;}
  };

  const batchDialog=$("#vw-batch-dialog"), batchForm=$("#vw-batch-form"), batchError=$("#vw-batch-error");
  $("#vw-batch-type").innerHTML=options(types,"浮点数");
  function batchNames(){
    const prefix=$("#vw-batch-prefix").value.trim(),count=Number($("#vw-batch-count").value),start=Number($("#vw-batch-start").value);
    return Array.from({length:Math.min(200,Math.max(0,count||0))},(_,index)=>prefix+(start+index));
  }
  function updateBatch(){
    const names=batchNames();
    $("#vw-batch-init-field").hidden=$("#vw-batch-type").value==="组对象";
    $("#vw-batch-preview").textContent=names.length?`${names.length} 个对象 · ${names.slice(0,3).join("、")}${names.length>3?" … "+names.at(-1):""}`:"";
  }
  batchForm.oninput=updateBatch;
  batchForm.onsubmit=async e=>{
    e.preventDefault();if(saving)return;
    const names=batchNames(),type=$("#vw-batch-type").value,initial=$("#vw-batch-init").value,note=$("#vw-batch-note").value;
    const message=names.map(name=>nameError(name,type)).find(Boolean);
    if(message){setError(batchError,message);return;}
    const variables=names.map(name=>type==="组对象"?{name,type,note,members:[]}:
      {name,type,note,init:type==="字符串"?initial:initial.trim()||"0"});
    const submit=$('[type="submit"]',batchForm);
    submit.disabled=true;
    try{
      await patch({op:"add_variables",variables,after:current},batchRevision);
      batchDialog.close();search.value="";replaceSelection(names);await refresh();
      revealSelection();
      notify(`已增加 ${names.length} 个对象`);
    }catch(err){setError(batchError,err.message);}
    finally{submit.disabled=false;}
  };
  $("#vw-batch").onclick=()=>{
    $("#vw-batch").closest("details").open=false;
    batchRevision=read();setError(batchError,"");updateBatch();batchDialog.showModal();
  };
  $("#vw-copy").onclick=copyVariables;
  $("#vw-paste").onclick=pasteVariables;
  $("#vw-add").onclick=()=>openEditor();
  for(const button of $$("[data-vw-close]"))button.onclick=()=>{if(!saving)button.closest("dialog").close();};
  for(const dialog of [editor,batchDialog,deleteDialog])dialog.oncancel=e=>{if(saving||isComposing())e.preventDefault();};

  rows.onclick=e=>{
    const row=e.target.closest("[data-vname]");if(!row)return;
    const v=find(row.dataset.vname);
    if(!v)return;
    const inline=e.target.closest("[data-inline]");
    if(inline){
      if(e.ctrlKey||e.metaKey||e.shiftKey){selectRow(v.name,{add:e.ctrlKey||e.metaKey,range:e.shiftKey});return;}
      if(!updatingTable&&!saving){selectRow(v.name);inlineEdit(row,v,inline.dataset.inline);}
      return;
    }
    if(e.target.closest("input,select,button")||saving)return;
    selectRow(v.name,{add:e.ctrlKey||e.metaKey,range:e.shiftKey});
  };
  rows.onmousedown=e=>{
    if(e.button===0&&(e.shiftKey||e.ctrlKey||e.metaKey)&&!e.target.closest("input,select,button"))e.preventDefault();
  };
  rows.ondblclick=e=>{
    const v=find(e.target.closest("[data-vname]")?.dataset.vname);
    if(v&&!saving&&!e.target.closest("input,select,button"))openEditor(v,e.target.closest("[data-part]")?.dataset.part);
  };
  rows.onchange=e=>{
    const v=find(e.target.closest("[data-vname]")?.dataset.vname);
    if(!v)return;
    if(e.target.matches(".vw-hold")){
      patchTable({op:"edit_variable",name:v.name,value:{power_hold:e.target.checked}});
    }else if(e.target.matches(".vw-type-select")&&e.target.value!==v.type){
      const type=e.target.value;
      if(v.pointer||v.alarms?.length||v.save?.save_flag||v.members?.length){
        e.target.value=v.type;openEditor(v,undefined,type);
      }else patchTable({op:"edit_variable",name:v.name,value:{type}});
    }
  };
  search.oninput=render;

  function handleKey(e){
    const key=e.key.toLowerCase(),ctrl=e.ctrlKey||e.metaKey;
    const row=e.target.closest("[data-vname]");
    if(key==="enter"&&e.target.dataset.part&&row){e.preventDefault();openEditor(find(row.dataset.vname),e.target.dataset.part);return;}
    if(ctrl&&key==="c"&&selected.size){e.preventDefault();copyVariables();}
    else if(ctrl&&key==="v"&&clipboard.length){e.preventDefault();pasteVariables();}
    else if(key==="delete"&&selected.size){e.preventDefault();confirmDelete([...selected]);}
  }
  const defaultWidths=[62,210,105,94,205,91,104,174,108];
  const columns=$$("col",grid), headers=$$("th",grid);
  let customWidths=null;
  try{
    const saved=JSON.parse(localStorage.getItem("mcgs-realtime-column-widths"));
    if(Array.isArray(saved)&&saved.length===columns.length&&saved.every(width=>Number.isFinite(width)&&width>0)) {
      customWidths=saved;
    }
  }catch(_){}
  const setWidths=()=>{
    const widths=customWidths||defaultWidths;
    const total=widths.reduce((sum,width)=>sum+width,0);
    columns.forEach((col,i)=>col.style.width=customWidths?`${widths[i]}px`:`${100*widths[i]/total}%`);
    if(customWidths) grid.style.setProperty("--vw-table-width",`${total}px`);
    else grid.style.removeProperty("--vw-table-width");
  };
  const renderedWidths=()=>headers.map(cell=>cell.getBoundingClientRect().width/uiScale);
  const resizedWidths=(widths,index,delta)=>{
    const next=[...widths];
    next[index]=Math.max(52,Math.min(1000,widths[index]+delta));
    return next;
  };
  const rememberWidths=()=>{try{localStorage.setItem("mcgs-realtime-column-widths",JSON.stringify(customWidths));}catch(_){}};
  for(const [i,th] of headers.entries()){
    const text=th.textContent.trim();
    if(!th.title) th.title=text;
    if(th.dataset.sort){
      const button=document.createElement("button");
      button.type="button";button.className="vw-sort";
      button.innerHTML=`${esc(text)}<span data-sort-arrow aria-hidden="true"></span>`;
      button.onclick=()=>{
        const key=th.dataset.sort;
        sort={key,descending:key!=="serial"&&sort.key===key&&!sort.descending};
        render();
      };
      th.replaceChildren(button);
    }
    const grip=document.createElement("button");
    grip.type="button";grip.className="vw-resize";grip.setAttribute("aria-label",`调整${text}列宽`);
    let drag=null;
    grip.onpointerdown=e=>{
      if(e.button!==0)return;
      drag={widths:renderedWidths(),previous:customWidths,x:e.clientX};
      grip.setPointerCapture(e.pointerId);
    };
    grip.onpointermove=e=>{
      if(!drag)return;
      const delta=(e.clientX-drag.x)/uiScale;
      customWidths=delta?resizedWidths(drag.widths,i,delta):drag.previous;
      setWidths();
    };
    grip.onlostpointercapture=()=>{
      if(drag&&customWidths!==drag.previous) rememberWidths();
      drag=null;
    };
    grip.onkeydown=e=>{
      if(!["ArrowLeft","ArrowRight"].includes(e.key))return;
      e.preventDefault();e.stopPropagation();
      customWidths=resizedWidths(renderedWidths(),i,e.key==="ArrowRight"?10:-10);
      setWidths();rememberWidths();
    };
    th.append(grip);
  }
  setWidths();
  return {render,refreshIds,reset,handleKey};
};
