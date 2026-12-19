(() => {
  const $ = (s) => document.querySelector(s);
  const $$ = (s) => Array.from(document.querySelectorAll(s));
  const uiScale=Number(getComputedStyle(document.documentElement).zoom)||1;
  let project = null, revision = 0, curWin = "", selected = null, tab = "base", winTab = "base";
  let selectedNames = [], canvasClipboard = [], clipboardGroups = [], clipboardOffset = 0, showControlNames = false, composing = false;
  let groupMemberEdit = false;
  function setSelection(names = []) {
    const units = [...new Set([...new Set(names)].map(selectionUnit))];
    const last = units.at(-1);
    selectedNames = units.flat();
    selected = last?.[0] || null;
    $("#btn-copy").disabled=!selected;
  }
  let zoom = 1, dragging = null, pollTimer = null, stateIndex = 0;
  let hashApplied = false;
  let openTabs = [];          // 已打开的窗口标签（多窗口同时编辑，参考原厂）
  const collapsed = new Set();
  const stateByWin = {};      // 每个窗口记住自己的状态索引

  // 兼容旧工程的显示占位文本；新工程使用明确的空字符串或null
  const EMPTY = new Set(["", "(无)", "(空)", "(空文本)", "(默认)", "(无图片)", "(无填充)", "(有图片)", "(无边线)", "(无边框)", "无", null]);
  const H_ALIGN = ["水平靠左", "水平居中", "水平靠右"];   // 对齐文案要具体（设计要求）
  const V_ALIGN = ["垂直靠上", "垂直居中", "垂直靠下"];
  // 边线：有无取决于边线颜色（清除颜色=无边线，写入文件 pen vt=0）；宽度 1..30（写入文件 pen width）
  function borderCssStyle(c){
    if(isEmpty(c.border)) return "none";
    const w=Math.max(1,Math.min(30,+c.borderWidth||1));
    return `${w}px solid ${rgb(c.border)}`;
  }
  const BT = ["无", "普通", "三维"];

  function toast(msg, err=false) {
    const t = $("#toast"); t.textContent = msg; t.className = "toast show" + (err?" err":"");
    clearTimeout(t._tm); t._tm = setTimeout(()=>t.className="toast", 2200);
  }
  const isEmpty = (v) => v == null || EMPTY.has(String(v)) || EMPTY.has(v);
  // 颜色：v2 [R,G,B] 或 v1 "(R,G,B)"；EMPTY → transparent
  function rgb(a) {
    if (isEmpty(a)) return "transparent";
    if (Array.isArray(a)) return `rgb(${a[0]},${a[1]},${a[2]})`;
    const m = String(a).match(/\((\d+)\s*,\s*(\d+)\s*,\s*(\d+)\)/);
    return m ? `rgb(${m[1]},${m[2]},${m[3]})` : "transparent";
  }
  // 边线：EMPTY → none；兼容 v2 数组 [R,G,B]、"(R,G,B) 宽N" 字符串、以及带 borderWidth 的写法
  function borderCss(v) {
    if (isEmpty(v)) return "none";
    if (Array.isArray(v)) return `1px solid ${rgb(v)}`;          // v2 数组（矩形/圆角/椭圆默认就是这种）
    const m = String(v).match(/\((\d+)\s*,\s*(\d+)\s*,\s*(\d+)\)/);
    if (!m) return "none";
    const w = (String(v).match(/宽\s*(\d+)/) || [])[1] || "1";
    return `${w}px solid rgb(${m[1]},${m[2]},${m[3]})`;
  }
  // 颜色 → #rrggbb：支持 [r,g,b]、"(r,g,b)"（旧工程颜色格式）、"#RRGGBB"、数字 COLORREF/RGB
  const hex = (a) => {
    if(Array.isArray(a) && a.length>=3) return "#"+a.slice(0,3).map(x=>(+x).toString(16).padStart(2,"0")).join("");
    if(typeof a === "string"){
      const t=a.trim();
      if(/^#?[0-9a-fA-F]{6}$/.test(t)) return "#"+(t[0]==="#"?t.slice(1):t).toLowerCase();
      const m=t.match(/^\(?\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*\)?$/);
      if(m) return "#"+[m[1],m[2],m[3]].map(x=>(+x).toString(16).padStart(2,"0")).join("");
      return "";
    }
    if(typeof a === "number"){
      const r=(a>>16)&255, g=(a>>8)&255, b=a&255;
      return "#"+[r,g,b].map(x=>x.toString(16).padStart(2,"0")).join("");
    }
    return "";
  };
  const parseHex = (s) => { const m=/^#?([\da-f]{2})([\da-f]{2})([\da-f]{2})$/i.exec(s); return m?[parseInt(m[1],16),parseInt(m[2],16),parseInt(m[3],16)]:null; };
  const esc = (s) => String(s??"").replace(/[&<>"]/g, c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
  // 变量类型判定（工程JSON variables 用 type 字符串；native 用 kind 数字：1整数/2浮点/3字符）
  const varKindOf = (v) => {
    if (!v) return 1;
    if (v.kind != null) return +v.kind;
    const t = String(v.type == null ? "" : v.type).trim();
    // type 可能是中文（工程JSON/导出）也可能是数字 1/2/3（接口直传），两种都认
    const n = Number(t);
    if (n === 1 || n === 2 || n === 3) return n;
    return ({"整数":1, "浮点数":2, "浮点":2, "字符串":3, "字符":3, "开关":1, "组对象":0xffffffff}[t]) || 1;
  };

  const variableTypes = {1:"整数",2:"浮点数",3:"字符串",[0xffffffff]:"组对象"};
  const numericVariables = ["整数","浮点数"];
  const scalarVariables = [...numericVariables,"字符串"];
  const alarmVariables = [...numericVariables,"组对象"];
  const intersectTypes = (left,right) => left.filter(type=>right.includes(type));
  const variableType = v => variableTypes[varKindOf(v)];

  // ---------- 变量引用检查（2026-11-22 设计要求）----------
  // 从变量/表达式文本里提取可能的对象名：中英文标识符，排除 $系统变量、数字、关键字。
  const VAR_KEYWORDS = new Set(["AND","OR","NOT","TRUE","FALSE","MOD","DIV","SHL","SHR",
    "and","or","not","true","false","mod","div","if","then","else"]);
  // 显示输出类型匹配（2026-11-22，按 MCGS 原生「显示类型」三项）：
  // 开关量输出 switch / 数值量输出 number / 字符串输出 string。
  // 返回问题描述数组；空数组 = 匹配。常量也参与检查。
  function systemOutputType(raw, types) {
    const direct = types[raw.toLowerCase()];
    if (direct === "string" || direct === "number") return direct;
    const parts = raw.match(/"[^"]*"|'[^']*'|\$[A-Za-z_][A-Za-z_0-9]*|\+|\S/g) || [];
    const isSystemString = part => types[part.toLowerCase()] === "string";
    if (parts.length > 1 && parts.length % 2 === 1 && parts.some(isSystemString) &&
        parts.every((part, index) => index % 2 ? part === "+" :
          isSystemString(part) || /^("[^"]*"|'[^']*')$/.test(part))) return "string";
    return null;
  }
  function outputTypeIssues(expr, otype) {
    const raw = String(expr == null ? "" : expr).trim();
    const out = [];
    if (!raw) return out;
    const ot = (otype === "int") ? "number" : (otype === "float" ? "number" : otype);
    const otName = ({ switch: "开关", number: "数值", string: "字符串" }[ot]) || "数值";
    const type = systemOutputType(raw, COMP_DEFAULTS.system_variables || {});
    if (type) {
      if (type === "string" && ot !== "string") out.push("系统变量表达式是字符串，请选择字符串输出");
      if (type === "number" && ot === "string") out.push("系统变量是数值，请选择数值或开关输出");
      return out;
    }
    // 1) 字符串常量
    if (/^"[^"]*"$/.test(raw) || /^'[^']*'$/.test(raw)) {
      if (ot !== "string") out.push(`字符串常量与「${otName}」类型不匹配（类型应选字符串）`);
      return out;
    }
    // 2) 数值常量
    if (/^[+-]?(\d+(\.\d*)?|\.\d+)$/.test(raw)) {
      if (ot === "string") out.push("数值常量与「字符串」类型不匹配（类型应选数值）");
      return out;
    }
    // 3) 变量 / 表达式
    (project.variables||[]).filter(v=>v.name===raw).map(v=>v.name).forEach(n => {
      const v = (project.variables || []).find(x => x.name === n);
      if (!v) return;                          // 未定义变量走「未知对象」提示
      const k = varKindOf(v);
      const kt = variableType(v);
      if (ot === "string" && k !== 3) out.push(`「${n}」是${kt}，字符串显示需字符串变量`);
      else if (ot === "switch" && ![1,2].includes(k)) out.push(`「${n}」是${kt}，开关显示需整数或浮点变量`);
      else if (ot === "number" && ![1,2].includes(k)) out.push(`「${n}」是${kt}，数值显示需整数或浮点变量`);
    });
    return out;
  }
  // 表达式输入时就地更新类型匹配提示（不重建面板，避免输入时光标丢失）
  function refreshOutputTypeHint(el, otype) {
    if (!el) return;
    const grp = el.closest(".group") || document;
    grp.querySelectorAll(".insp-type-err").forEach(t => t.remove());
    const issues = outputTypeIssues(el.value, otype);
    if (!issues.length) { if(!el.closest(".field")?.nextElementSibling?.matches(".insp-unknown-err") && !grp.querySelector(".insp-unknown-err")) el.classList.remove("input-invalid"); return; }
    el.classList.add("input-invalid");
    const tip = document.createElement("div");
    tip.className = "insp-inline-err insp-type-err";
    tip.textContent = "类型不匹配：" + issues.join("；");
    (el.closest(".field") || el.parentElement).insertAdjacentElement("afterend", tip);
  }

  // 变量名规范（2026-11-22 按 MCGS 原厂校验规则实测提取）：
  //  · 不能以数字或下划线开头（"变量名不能以数字或下划线开头！"）
  //  · 只能由字母、数字和下划线构成（"变量名只能由字母、数字和下划线(_)构成！"）
  //  · 不能以 ! 或 $ 开头（设计要求口述；$ 是系统变量前缀）
  //  · 不能与脚本关键字相同（"[%s]不能与脚本关键字相同！"）
  // 返回 "" = 合法；否则返回错误原因。
  function varNameError(name) {
    const s = String(name == null ? "" : name).trim();
    if (!s) return "变量名不能为空";
    if (/^[!$]/.test(s)) return "变量名不能以 ! 或 $ 开头";
    if (/^[0-9_]/.test(s)) return "变量名不能以数字或下划线开头";
    if (!/^[A-Za-z0-9_\u3400-\u9fff]+$/.test(s)) return "变量名只能由字母、数字和下划线构成";
    if (VAR_KEYWORDS.has(s) || SCRIPT_KEYWORDS.has(s.toUpperCase())) return "变量名不能与脚本关键字相同";
    return "";
  }
  // MCGS 脚本关键字（用于变量命名与表达式校验，来源：原厂语法检查项）
  const SCRIPT_KEYWORDS = new Set(["IF","THEN","ELSE","ENDIF","WHILE","ENDWHILE","ENDWHILE",
    "FUNCTION","SUB","RETURN","DIM","AS","INTEGER","FLOAT","STRING","BOOL","AND","OR","NOT",
    "TRUE","FALSE","MOD","DIV","SHL","SHR","EXIT","FOR","NEXT","DO","LOOP","CASE","SELECT"]);
  // 表达式校验（对齐原厂校查项）：括号配对、运算符位置、两个表达式相邻。
  // 返回 [] = 无问题；否则返回问题描述数组。
  function exprIssues(expr) {
    const s = String(expr == null ? "" : expr).trim();
    const out = [];
    if (!s) return out;
    // 字符串常量引号必须成对（2026-11-22 设计要求：`"你好"` 合法，`"你好` 是错误，导出会拒）
    const dq = (s.match(/"/g) || []).length;
    if (dq % 2 !== 0) out.push("字符串常量的双引号未闭合");
    // 括号配对（引号内不算）
    const clean = s.replace(/"[^"]*"/g, '""').replace(/'[^']*'/g, '""');
    let depth = 0, bad = false;
    for (const ch of clean) {
      if (ch === "(") depth++;
      else if (ch === ")") { depth--; if (depth < 0) { bad = true; break; } }
    }
    if (bad || depth !== 0) out.push("括号不配对");
    // 运算符连续 / 结尾是运算符
    const operators=clean.replace(/<=|>=|<>|!=|==/g,"=");
    if (/[*/=<>]\s*[*/=<>]/.test(operators)) out.push("操作符号的位置不正确（运算符相连）");
    if (/[+\-*/=<>]\s*$/.test(clean)) out.push("缺少操作符后的操作数");
    // 两个表达式直接相邻（"1 2" / "变量 变量" / "1 变量"，中间没有运算符）
    if (/\d\s+\d/.test(clean)
        || (/[A-Za-z0-9_\u3400-\u9fff)\]]\s+[A-Za-z0-9_\u3400-\u9fff(\[]/.test(clean)
            && !/\b(AND|OR|NOT|MOD|DIV)\b/i.test(clean))) out.push("两个表达式不能直接相连（缺操作符）");
    return out;
  }
  // 表达式字段允许：单数值 / 单变量 / 表达式——只要不是空即视为可接受输入（不做命名限制）。
  function isPlainNumber(s) {
    return /^[+-]?(\d+(\.\d*)?|\.\d+)$/.test(String(s == null ? "" : s).trim());
  }
  // 变量输入非法：标红 + 属性区内联提示，保留用户输入（2026-11-22 设计要求：不清空）。
  function markVarInvalid(el, msg) {
    if (!el) return;
    el.classList.add("input-invalid");
    const row = el.closest(".row") || el.parentElement;
    if (!row || !row.parentElement) return;
    const scope = row.closest(".group") || row.parentElement;
    let tip = scope.querySelector(".insp-inline-err");
    if (!tip) {
      tip = document.createElement("div");
      tip.className = "insp-inline-err";
      row.insertAdjacentElement("afterend", tip);   // 提示紧跟输入行
    }
    tip.textContent = msg;
  }
  function clearVarInvalid(el) {
    if (!el) return;
    el.classList.remove("input-invalid");
    const row = el.closest(".row") || el.parentElement;
    const scope = row && (row.closest(".group") || row.parentElement);
    if (scope) scope.querySelectorAll(".insp-inline-err, .insp-unknown-err").forEach(t => t.remove());
  }
  // 未知对象提示（2026-11-22 设计要求，对齐原厂 `组态错误! "%s"--未知对象 是否创建对象？`）：
  // 输入里引用了未定义变量 → 输入框标红 + 属性区内联红框「未知对象「X」是否添加变量？[是][否]」。
  // 是 → 弹创建变量窗（类型+初值）；否 → 只关提示、不创建。
  async function openVariableCreate({name="",allowed=scalarVariables,state,reservedName,lockName=false}={}){
    if(document.querySelector("#reference-variable-dialog"))return null;
    if(!state){
      const openId=openedProjectId;
      if(!await flushPatches()||openId!==openedProjectId)return null;
      state={revision,openId};
    }
    if(document.querySelector("#reference-variable-dialog"))return null;
    if(state.openId!==openedProjectId||state.revision!==revision){
      toast("工程已更新，请重新打开属性后创建变量。",true);
      return null;
    }
    const dialog=document.createElement("dialog");
    dialog.id="reference-variable-dialog";
    dialog.className="vw-dialog vw-batch-dialog";
    dialog.setAttribute("aria-labelledby","reference-variable-title");
    dialog.innerHTML=`<form>
      <header class="dialog-head"><h2 id="reference-variable-title">新建变量</h2></header>
      <div class="dialog-body">
        <div class="variable-name-row">
          <label class="field"><span>变量名称</span><input type="text" name="name" required value="${esc(name)}" autocomplete="off" ${lockName?"readonly":""}></label>
          <label class="config-choice"><input type="checkbox" name="hold">掉电保持</label>
        </div>
        <div class="field"><span id="reference-type-title">变量类型</span>
          <div class="type-choices" role="radiogroup" aria-labelledby="reference-type-title">
            ${allowed.map((type,i)=>`<label class="type-choice"><input type="radio" name="type" value="${esc(type)}" ${i===0?"checked":""}><span>${esc(type)}</span></label>`).join("")}
          </div>
        </div>
        <label class="field"><span>初值</span><input type="text" name="initial" value="0"></label>
        <label class="field"><span>注释</span><input type="text" name="note" autocomplete="off"></label>
        <p class="insp-inline-err" role="alert" hidden></p>
      </div>
      <footer class="dialog-foot"><button class="button" type="button">取消</button><button class="button primary" type="submit">创建</button></footer>
    </form>`;
    document.body.append(dialog);
    const form=dialog.querySelector("form"), fields=form.elements;
    const error=dialog.querySelector("[role=alert]");
    const cancel=dialog.querySelector("button[type=button]"), submit=dialog.querySelector("button[type=submit]");
    const showError=message=>{error.textContent=message;error.hidden=!message;};
    let result=null;
    const updateType=()=>{
      const group=fields.type.value==="组对象";
      fields.initial.disabled=fields.hold.disabled=group;
    };
    form.querySelectorAll('[name="type"]').forEach(el=>el.onchange=updateType);
    updateType();
    cancel.onclick=()=>dialog.close();
    dialog.oncancel=e=>{if(submit.disabled)e.preventDefault();};
    form.onsubmit=async e=>{
      e.preventDefault();
      if(submit.disabled)return;
      const value=fields.name.value.trim(), type=fields.type.value;
      const message=varNameError(value)||((project?.variables||[]).some(v=>v.name===value)?"变量名已存在。":"");
      if(message||value===reservedName){showError(message||"该名称已用于当前正在编辑的变量。");return;}
      cancel.disabled=submit.disabled=true;
      showError("");
      try{
        const raw=fields.initial.value;
        const variable={name:value,type,note:fields.note.value};
        if(type!=="组对象"){
          variable.init=type==="字符串"?raw:raw.trim()||"0";
          variable.power_hold=fields.hold.checked;
        }
        const response=await api("/api/patch",{op:"add_variables",variables:[variable],
          expect_revision:state.revision,expect_open_id:state.openId});
        if(!response.ok)throw new Error(response.error||"创建变量失败");
        if(state.openId===openedProjectId)revision=response.revision;
        await refresh(true);
        if(state.openId===openedProjectId){
          result={name:value,type,revision:response.revision};
          toast("已创建变量 "+value);
        }
        dialog.close();
      }catch(err){
        showError(err.message);
      }finally{cancel.disabled=submit.disabled=false;}
    };
    return new Promise(resolve=>{
      dialog.onclose=()=>{dialog.remove();resolve(result);};
      dialog.showModal();
    });
  }

  function markUnknownVars(el, names, allowed=scalarVariables, onCreated) {
    if (!el) return;
    const row = el.closest(".row") || el.parentElement;
    if (!row || !row.parentElement) return;
    const scope = row.closest(".group") || row.parentElement;
    scope.querySelectorAll(".insp-unknown-err").forEach(t => t.remove());
    el.classList.add("input-invalid");
    const tip = document.createElement("div");
    tip.className = "insp-inline-err insp-unknown-err";
    const list = names.map(n => `「${n}」`).join("、");
    tip.innerHTML = `<span class="iu-text">未知对象${esc(list)}，是否添加变量？</span>` +
      `<span class="iu-btns"><button type="button" class="iu-yes">是</button>` +
      `<button type="button" class="iu-no">否</button></span>`;
    row.insertAdjacentElement("afterend", tip);
    tip.querySelector(".iu-no").onclick = () => { tip.remove(); el.classList.remove("input-invalid"); el.focus(); };
    tip.querySelector(".iu-yes").onclick = async () => {
      if(names.length===1){
        const created=await openVariableCreate({name:names[0],allowed});
        if(created){
          tip.remove();el.classList.remove("input-invalid");
          onCreated?.(created.name);
        }
        return;
      }
      tip.remove(); el.classList.remove("input-invalid");
      for(const name of names){
        if(project.variables.some(variable=>variable.name===name))continue;
        if(!await openVariableCreate({name,allowed}))break;
      }
    };
  }
  // 检测输入里引用的未定义变量；有则提示「是否添加变量」。
  // 返回 true = 存在未知对象（调用方据此决定是否提示，不影响正常写入）。
  function checkUnknownOnInput(el, expr) {
    const raw = String(expr == null ? "" : expr).trim();
    if (!raw) { clearVarInvalid(el); return false; }
    const defined = new Set((project.variables || []).map(v => v.name));
    const names = extractVarNames(raw);
    const unknown = names.filter(n => n && !defined.has(n) && !varNameError(n));
    if (!unknown.length) { clearVarInvalid(el); return false; }
    markUnknownVars(el,unknown);
    return true;
  }
  function checkBoundVariable(el,name,allowed){
    clearVarInvalid(el);
    if(!name)return true;
    const variable=(project.variables||[]).find(item=>item.name===name);
    if(!variable){
      const invalid=varNameError(name);
      if(invalid){markVarInvalid(el,invalid);return false;}
      const windowName=curWin, control=selected, openId=openedProjectId;
      const attribute=el.getAttributeNames().find(key=>["data-aprop","data-prop","data-func-arg","data-ra-var"].includes(key));
      const selector=`#inspector-body [${attribute}="${CSS.escape(el.getAttribute(attribute))}"]`;
      markUnknownVars(el,[name],allowed,created=>{
        if(openId!==openedProjectId||windowName!==curWin||control!==selected)return;
        const input=document.querySelector(selector);
        if(input){input.value=created;input.dispatchEvent(new Event("change"));}
      });
      return false;
    }
    if(!allowed.includes(variableType(variable))){
      markVarInvalid(el,`「${name}」是${variableType(variable)}，此处需要${allowed.join("或")}变量。`);
      return false;
    }
    return true;
  }
  function extractVarNames(expr) {
    const s = String(expr || "");
    // 去掉引号内字符串（避免把字符串内容当变量）
    const clean = s.replace(/"[^"]*"/g, " ").replace(/'[^']*'/g, " ");
    const found=[...clean.matchAll(/\d+(?:\.\d*)?(?:[eE][+-]?\d+)?|\$?[A-Za-z_\u3400-\u9fff][A-Za-z0-9_\u3400-\u9fff]*/g)]
      .filter(m=>!/^\d/.test(m[0]));
    return [...new Set(found.filter(m=>!VAR_KEYWORDS.has(m[0])&&!VAR_KEYWORDS.has(m[0].toUpperCase())&&!m[0].startsWith("$")&&!/^\s*\(/.test(clean.slice(m.index+m[0].length))).map(m=>m[0]))];
  }
  // 生成检查按钮 HTML：data-vcheck 指向要检查的输入控件的 data 属性选择器名
  function varCheckBtnHtml(prop, attr) {
    const a = attr || "data-prop";
    return `<button type="button" class="vcheck-btn" data-vcheck="${esc(prop)}" data-vattr="${a}" title="检查变量是否已定义">检查变量</button>`;
  }
  // 检查结果浮层（复用一个全局容器，避免多处 DOM）
  // 2026-11-22 设计要求：一次检查当前构件「所有」变量引用（变量操作/安全属性/可见度/绑定等），
  // 不是每个输入框一个按钮；按引用位置限制新建变量的类型。
  function bindingTypes(control,field){
    const bitMode=["bit","位","位显示","1",1];
    const bitDisplay=bitMode.includes(control.display_mode??control.bit_display);
    const bitOutput=control.output_category==="bit";
    const needsInteger=field==="binding"?bitDisplay||bitOutput&&control.same_variable:bitOutput;
    return needsInteger?["整数"]:numericVariables;
  }

  function collectCtlRefs(c) {
    // 返回 [{field, label, expr, isExpr}]；isExpr=false 的字段是「纯变量」，不能填数值/表达式。
    const out = [];
    if (!c) return out;
    const add = (field, label, val, isExpr, allowed=scalarVariables) => {
      if (val == null || val === "") return;
      if (typeof val !== "string") return;
      out.push({field, label, expr: val, isExpr: !!isExpr, allowed});
    };
    add("inputVar", "输入框变量", c.inputVar, false);
    add("displayVar", "显示变量", c.displayVar, false);
    add("alarmObject", "报警对象", c.alarmObject, false, alarmVariables);
    add("binding", "变量显示", c.binding, false, bindingTypes(c,"binding"));
    add("output_binding", "设置变量", c.output_binding, false, bindingTypes(c,"output_binding"));
    add("enabledExpression", "使能表达式", c.enabledExpression, true, numericVariables);
    if (c.visibility && typeof c.visibility === "object") add("visibility.expression", "可见度", c.visibility.expression, true, numericVariables);
    else if (typeof c.visibility === "string") add("visibility", "可见度", c.visibility, true, numericVariables);
    add("expression", "显示输出表达式", c.expression, true, c.outputType==="string"?["字符串"]:numericVariables);
    (Array.isArray(c.actions) ? c.actions : []).forEach((a, i) => {
      if (a && typeof a === "object") {
        // v2 工程JSON：标准按钮动作目标在 target；旧分支可能用 var。窗口动作的 target 是窗口名，跳过。
        const isWinAct = ["openWindow","closeWindow","printWindow","strategy"].includes(a.action);
        if (!isWinAct) {
          const allowed=a.bit!=null?["整数"]:numericVariables;
          if (a.target) add(`actions[${i}].target`, "变量操作目标", a.target, false, allowed);
          else if (a.var) add(`actions[${i}].var`, "变量操作目标", a.var, false, allowed);
        }
      }
    });
    return out;
  }
  function vcCreateRowHtml(name, allowed=scalarVariables) {
    if(!allowed.length)return `<div class="vc-row vc-bad">${esc(name)} 的引用位置需要不同类型，请先修正引用。</div>`;
    return `<div class="vc-create-row" data-vcname="${esc(name)}">
      <span class="vc-name">${esc(name)}</span>
      <button type="button" class="vc-create" data-allowed="${esc(allowed.join(","))}">新建变量</button>
    </div>`;
  }
  function bindCreateRows(box) {
    box.querySelectorAll(".vc-create").forEach(button=>button.onclick=async()=>{
      const row=button.closest(".vc-create-row");
      const name=row.dataset.vcname;
      const created=await openVariableCreate({name,allowed:button.dataset.allowed.split(","),lockName:true});
      if(created) row.textContent="已创建 "+created.name;
    });
  }
  function openVarCheckPop(anchorEl, html) {
    let box = document.getElementById("var-check-pop");
    if (!box) { box = document.createElement("div"); box.id = "var-check-pop"; box.className = "var-check-pop wide"; document.body.appendChild(box); }
    box.innerHTML = html;
    const {left,bottom}=anchorEl?.getBoundingClientRect() || {left:40*uiScale,bottom:50*uiScale};
    box.style.left = Math.max(8, Math.min(left/uiScale, window.innerWidth/uiScale - 400)) + "px";
    box.style.top = Math.min(bottom/uiScale + 6, window.innerHeight/uiScale - 240) + "px";
    box.style.display = "block";
    box.querySelectorAll(".vc-close").forEach(b => b.onclick = () => { box.style.display = "none"; });
    bindCreateRows(box);
    return box;
  }
  // 单控件变量检查核心（2026-11-24 设计要求：构件检查与窗口检查共用）
  // 返回 {bad:[{label,value,reason}], missing:[name], all:[name], places:Map}
  function checkControlRefs(c) {
    const refs = collectCtlRefs(c);
    const defined = new Map((project.variables || []).map(v=>[v.name,v]));
    // ① 纯变量字段的合法性（2026-11-22 设计要求：变量操作等变量框不能填数值/表达式）
    //    表达式字段允许 单数值/单变量/表达式，只做括号与运算符检查。
    const bad = [];
    refs.forEach(r => {
      const raw = String(r.expr || "").trim();
      if (!raw) return;
      if (!r.isExpr) {
        if (isPlainNumber(raw)) { bad.push({label: r.label, value: raw, reason: "这里是变量名，不能填数值"}); return; }
        const err = varNameError(raw);
        if (err) bad.push({label: r.label, value: raw, reason: err});
      } else {
        exprIssues(raw).forEach(msg => bad.push({label: r.label, value: raw, reason: msg}));
      }
    });
    // ③ 显示输出「表达式 ↔ 类型」匹配（2026-11-24 设计要求）：
    // 面板里已有红字提示，但点「检查」也必须报出来，否则会误判为"组态设置正确"。
    if (c.kind === "标签") {
      const _o = (c.output && typeof c.output === "object") ? c.output : null;
      const _on = _o ? !!_o.enabled : !!c.showOutput;
      if (_on) {
        const _expr = (_o ? (_o.expression || _o.var) : (c.expression || c.displayVar)) || "";
        const _ot = (_o ? _o.type : c.outputType) || "number";
        outputTypeIssues(_expr, _ot).forEach(msg =>
          bad.push({ label: "显示输出类型", value: String(_expr), reason: msg }));
      }
    }
    // ② 汇总变量名 → 引用位置（表达式字段提取标识符；变量字段整串即名字）
    const places = new Map(), choices = new Map();
    for(const ref of refs){
      const raw=ref.expr.trim();
      const names=ref.isExpr?extractVarNames(raw):[raw];
      for(const name of names){
        const item=defined.get(name);
        if(!name||!item&&varNameError(name))continue;
        if(!places.has(name))places.set(name,[]);
        places.get(name).push(ref.label);
        const direct=!ref.isExpr||name===raw;
        const allowed=direct?ref.allowed:scalarVariables;
        if(item&&direct&&!allowed.includes(variableType(item))&&!(c.kind==="标签"&&ref.field==="expression")){
          bad.push({label:ref.label,value:name,reason:`此处需要${allowed.join("或")}变量`});
        }
        choices.set(name,choices.has(name)?intersectTypes(choices.get(name),allowed):allowed);
      }
    }
    const all = [...places.keys()];
    const missing = all.filter(n => !defined.has(n));
    return {bad,missing,all,places,choices};
  }
  // 当前构件全量变量检查；未选构件而选中窗口时 → 检查窗口内全部控件（2026-11-24 设计要求）
  function showCtlVarCheck() {
    const c = curCtl();
    if (!c) {
      const wn = selWin || curWin;
      const w = (project.windows || []).find(o => o.name === wn);
      if (!w) { toast("先选中一个构件或窗口", true); return; }
      const ctrls = w.controls || [];
      if (!ctrls.length) {
        openVarCheckPop(document.getElementById("btn-insp-vcheck"),
          `<div class="vc-head">窗口检查 · ${esc(w.name)}</div><div class="vc-row vc-ok">✓ 窗口内没有控件，无需检查</div><button type="button" class="vc-close vc-close-main">关闭</button>`);
        return;
      }
      // 逐控件聚合
      let badN = 0;
      const missMap = new Map();          // name -> {places:Set, ctls:Set}
      const badBlocks = [];
      ctrls.forEach(cc => {
        const r = checkControlRefs(cc);
        if (r.bad.length) {
          badN += r.bad.length;
          badBlocks.push(`<div class="vc-row vc-bad">▸ ${esc(cc.name)}（${r.bad.length} 项）</div>`
            + r.bad.map(x => `<div class="vc-row vc-dim">　${esc(x.label)} = ${esc(x.value)}　→　${esc(x.reason)}</div>`).join(""));
        }
        r.missing.forEach(n => {
          if (!missMap.has(n)) missMap.set(n, {places:new Set(),ctls:new Set(),allowed:r.choices.get(n)});
          else missMap.get(n).allowed=intersectTypes(missMap.get(n).allowed,r.choices.get(n));
          missMap.get(n).places.add((r.places.get(n) || []).join("、"));
          missMap.get(n).ctls.add(cc.name);
        });
      });
      let html = `<div class="vc-head">窗口检查 · ${esc(w.name)}（${ctrls.length} 个控件）</div>`;
      const missList = [...missMap.keys()];
      if (!badN && !missList.length) {
        html += `<div class="vc-ok-big"><div class="vc-ok-text">窗口检查完毕！<br>${esc(w.name)} 内 ${ctrls.length} 个控件全部正确，没有错误！</div></div><button type="button" class="vc-close vc-close-main">关闭</button>`;
        openVarCheckPop(document.getElementById("btn-insp-vcheck"), html);
        return;
      }
      if (badN) html += `<div class="vc-row vc-bad">【填写不合法】${badN} 项</div>` + badBlocks.join("");
      if (missList.length) {
        html += `<div class="vc-row vc-bad">未定义变量：</div>`;
        missList.forEach(n => {
          const m = missMap.get(n);
          html += vcCreateRowHtml(n,m.allowed);
          html += `<div class="vc-row vc-dim">引用位置：${esc([...m.ctls].join("、"))} → ${esc([...m.places].filter(Boolean).join("；") || "变量字段")}</div>`;
        });
      }
      html += `<button type="button" class="vc-close vc-close-main">关闭</button>`;
      openVarCheckPop(document.getElementById("btn-insp-vcheck"), html);
      return;
    }
    const {bad,missing,all,places,choices}=checkControlRefs(c);
    // 全部通过：对齐原厂提示「组态结果检查完毕！组态设置正确，没有错误！」（2026-11-22 设计要求）
    if (!bad.length && !missing.length) {
      const okHtml = `<div class="vc-ok-big">
        <div class="vc-ok-text">组态结果检查完毕！<br>组态设置正确，没有错误！</div>
      </div><button type="button" class="vc-close vc-close-main">关闭</button>`;
      openVarCheckPop(document.getElementById("btn-insp-vcheck"), okHtml);
      return;
    }
    let html = `<div class="vc-head">变量检查 · ${esc(c.name || "")}</div>`;
    if (bad.length) {
      html += `<div class="vc-row vc-bad">【填写不合法】${bad.length} 项</div>`;
      bad.forEach(x => { html += `<div class="vc-row vc-bad">${esc(x.label)} = ${esc(x.value)}　→　${esc(x.reason)}</div>`; });
    }
    if (all.length && missing.length) {
      html += `<div class="vc-row vc-bad">未定义：</div>`;
      missing.forEach(n => {
        html += vcCreateRowHtml(n,choices.get(n));
        html += `<div class="vc-row vc-dim">引用位置：${esc(places.get(n).join("、"))}</div>`;
      });
    } else if (all.length) {
      html += `<div class="vc-row vc-ok">✓ 变量均已定义：${esc(all.join("、"))}</div>`;
    }
    html += `<button type="button" class="vc-close vc-close-main">关闭</button>`;
    openVarCheckPop(document.getElementById("btn-insp-vcheck"), html);
  }

  // 图片：v2 工程JSON用数组 ["抬起.png","按下.png"] / ["0态.png","1态.png"]；兼容旧字符串（斜杠分隔、N= 前缀）
  function cleanImage(v) {
    v = String(v == null ? "" : v).replace(/^\s*\d+\s*=\s*/, "");
    return v.trim();
  }
  // 取图片列表：数组直接返回；字符串按 / 拆
  function imageList(v) {
    if (isEmpty(v)) return [];
    if (Array.isArray(v)) return v.map(cleanImage).filter(x => x && !isEmpty(x));
    return String(v).split("/").map(cleanImage).filter(x => x && !isEmpty(x));
  }
  // 按当前状态取图片（标准按钮 2 态、动画类按状态序号）；单张恒定
  function imageForState(c, stIdx) {
    const list = imageList(c.image);
    if (!list.length) return "";
    if (list.length === 1 || !["标准按钮","动画按钮","动画显示"].includes(c.kind)) return list[0];
    return list[Math.min(stIdx, list.length - 1)];
  }
  function firstImage(v) { const l = imageList(v); return l.length ? l[0] : ""; }
  const imgUrl = (name) => "/assets/" + encodeURIComponent(name);

  // ---------- 数据 ----------
  const projectRequests=new Set([
    "/api/patch", "/api/undo", "/api/redo", "/api/check_mcp", "/api/validate",
    "/api/sync_from_mcp", "/api/update_mcp", "/api/upload_image", "/api/project/open", "/api/pick_json", "/api/window_display_order",
  ]);
  async function api(path, body, opts) {
    if(body && projectRequests.has(path)) body={expect_open_id:openedProjectId??null,...body};
    const opt = body ? {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)} : {};
    const r = await fetch(path, opt); const j = await r.json();
    // 2026-11-24：导出类接口用 {ok:false, need_confirm:true, diff} 表示"等待确认"，
    // 不是错误。opts.allowFail 让调用方自己判断，否则这里会抛异常，
    // 导致 need_confirm 分支永远进不去（表现为点「更新 MCP」直接"导出失败"）。
    if (!j.ok && j.revision === undefined && !(opts && opts.allowFail)) throw new Error(j.error || "请求失败");
    return j;
  }
  // 2026-11-25 设计要求：AI 生成状态条——AI 逐窗写工程JSON时在顶栏显示「正在生成 X…」
  // 与 revision 无关，所以必须在 refresh 的早退分支之前更新。
  function setAiBusy(ai){
    const el=$("#ai-busy"); if(!el) return;
    const on=!!(ai && ai.busy);
    if(el.hidden===!on){ el.hidden=!on; }
    if(on){
      const t=ai.text||"AI 正在生成…";
      const tx=$("#ai-busy-text");
      if(tx && tx.textContent!==t) tx.textContent=t;
    }
  }

  let connectEditorPage;
  // Keep the browser page distinct from HTTP health checks and preview tools.
  if (window.top === window && !navigator.webdriver && !/Headless/i.test(navigator.userAgent)
      && typeof EventSource !== "undefined") {
    document.title = "Mcgs Studio [" + location.port + "]";
    let stream;
    connectEditorPage = () => {
      if (!stream || stream.readyState === EventSource.CLOSED)
        stream = new EventSource("/api/editor-page");
    };
    connectEditorPage();
    window.addEventListener("pagehide", () => stream.close());
    window.addEventListener("pageshow", connectEditorPage);
  }

  let openedProjectId;
  let windowDisplay = {mode:"default"};
  async function refresh(force=false, status="已同步") {
    try {
      const v = await api("/api/version");
      connectEditorPage?.();
      setAiBusy(v.ai);
      // 前端代码自更新：改了 app.js/style.css 后，页面自动重载，不用手动强刷
      if (v.ui_build) {
        if (!window.__UI_BUILD) window.__UI_BUILD = v.ui_build;
        else if (v.ui_build !== window.__UI_BUILD) {
          if (sending || patchQueue.length || dragging || composing ||
              document.activeElement?.matches("input,textarea,[contenteditable=true]")) return;
          if (curWin && openedProjectId === v.open_id)
            sessionStorage.setItem("mcgs-reload-window",JSON.stringify([openedProjectId,curWin]));
          location.reload();
          return;
        }
      }
      if (!force && (dragging || sending || patchQueue.length || v.revision === revision && project && v.open_id === openedProjectId)) return;
      // 2026-11-22：属性面板输入框/文本域聚焦时不重建（打字中途重建会丢焦点和光标，
      // 表现为「表达式不好输入」）；失焦后下一次轮询自然补上。
      if (!force) {
        const ae = document.activeElement;
        if (ae && ae.closest && ae.closest("#inspector-body, .vw-inline-edit") &&
            (ae.tagName === "INPUT" || ae.tagName === "TEXTAREA")) return;
      }
      const p = await api("/api/project");
      // 2026-11-24 设计要求：空载体——未打开项目时显示欢迎页（新建/打开），编辑器主体隐藏
      if (p.loaded === false) { openedProjectId = undefined; setMcpPending(false); setWelcome(true); return; }
      const projectOpened = p.open_id !== openedProjectId;
      openedProjectId = p.open_id;
      groupMemberEdit = p.group_member_edit === true;
      if (projectOpened) {
        setSelection(); realtime.reset();
        groupMemberViews.clear();
        conditionPreviews.clear();
        hashApplied=false; collapsed.clear();
        for(const name of Object.keys(stateByWin)) delete stateByWin[name];
        canvasClipboard=[]; clipboardGroups=[]; clipboardOffset=0;
      }
      setWelcome(false);
      project = p.spec; revision = p.revision;
      windowDisplay = p.window_display || {mode:"default"};
      setMcpPending(p.mcp_pending);
      if (projectOpened) renderProjectName(p.open_id);
      $("#rev").textContent = "rev " + revision;
      // 默认只加载一个窗口标签（第一个非公共窗口）
      if (!hashApplied) {
        // URL hash 可指定初始窗口（#A06_公共框架）
        let hw = decodeURIComponent(location.hash.slice(1));
        const restore = sessionStorage.getItem("mcgs-reload-window");
        if (restore) {
          sessionStorage.removeItem("mcgs-reload-window");
          const [id,name] = JSON.parse(restore);
          if (id === openedProjectId) hw = name;
        }
        const first = (hw && project.windows.some(w=>w.name===hw)) ? hw
                    : (project.windows.find(w=>!w.public)?.name || project.windows[0]?.name);
        openTabs = first ? [first] : []; curWin = first || ""; selWin = curWin; stateIndex = 0; hashApplied = true;
        // 调试/定位用：?sel=控件名 自动选中该控件
        const preSel = new URLSearchParams(location.search).get("sel");
        if (preSel && editableControls().some(c=>c.name===preSel)) setSelection([preSel]);
        // 窗口默认全部折叠，不展开构件（双击窗口名才展开）
        project.windows.forEach(w=>collapsed.add(w.name));
      }
      // 清理已不存在的标签
      openTabs = openTabs.filter(n => project.windows.some(w=>w.name===n));
      if (!curWin || !openTabs.includes(curWin)) curWin = openTabs[0] || project.windows[0]?.name || "";
      if (!projectOpened) {
        const editable = new Set(editableControls().map(control=>control.name));
        setSelection(selectedNames.filter(name=>editable.has(name)));
      }
      renderProjectResolution();
      renderAll(); setStatus(status);
      if (document.body.classList.contains("mode-vars")) realtime.refreshIds();
      if (projectOpened && p.auto_mcp_pending) openMcpSyncDialog(p.open_id, {automatic:true});
    } catch(e) { setStatus("连接失败",true); toast(e.message,true); }
  }
  function setStatus(text,error=false){
    const status=$("#status");
    status.textContent=text;
    status.dataset.state=error?"error":text==="保存中…"?"pending":"ready";
  }
  function setMcpPending(pending){
    $("#mcp-save-status").hidden = !pending;
  }
  // ---------- 空载体欢迎页（2026-11-24 设计要求：打开载体是空的，人工新建/打开） ----------
  function setWelcome(on){
    document.body.classList.toggle("no-project", !!on);
    if(on) {
      document.body.classList.remove("creating-project");
      $("#wl-return").hidden = true;
    }
  }
  window.name="mcgs-"+location.port;
  function slotNotice(message, projects, full=false){
    const dialog=document.createElement("dialog");
    dialog.className="slot-notice";
    const text=document.createElement("p");
    text.textContent=message;
    dialog.append(text);
    for(const [port,path] of Object.entries(projects)){
      const link=document.createElement("a");
      link.href="http://127.0.0.1:"+Number(port)+"/";
      link.target="mcgs-"+port;
      const local=full && port===location.port;
      link.textContent=(local?"保存并关闭 ":"前往 ")+port+"　"+path;
      link.onclick=event=>{
        dialog.close();
        if(local){
          event.preventDefault();
          $("#btn-close-project").click();
        }
      };
      dialog.append(link);
    }
    const cancel=document.createElement("button");
    cancel.textContent="返回";
    cancel.onclick=()=>dialog.close();
    dialog.append(cancel);
    dialog.onclose=()=>dialog.remove();
    document.body.append(dialog);
    dialog.showModal();
  }

  async function requestProject(endpoint, data){
    const id=data.expect_open_id===undefined ? openedProjectId??null : data.expect_open_id;
    let confirmed;
    for(;;){
      const route=await api("/api/project/route",{endpoint,data,expect_open_id:id,confirm:confirmed});
      if(route.blocked){
        slotNotice(route.blocked,route.projects,route.full);
        return null;
      }
      if(route.offer){
        const message=route.offer===8889 ? "8888 已占用，是否启用备用端口 8889 打开工程？"
          : location.port+" 已占用，是否使用空闲端口 "+route.offer+" 打开工程？";
        if(!confirm(message)) return null;
        confirmed=route.offer;
        continue;
      }
      const r=route.local ? await api("/api/"+endpoint,{...data,expect_open_id:id}) : route;
      if(r.confirm_mcp_import){
        const choice=await confirmMcpImport(r.existing);
        if(!choice) return null;
        data={path:r.path,mcp_import:choice,import_token:r.import_token};
        continue;
      }
      if(r.opened_port){
        const port=r.opened_port;
        const page=window.open("http://127.0.0.1:"+Number(port)+"/","mcgs-"+port);
        if(!page) slotNotice("工程已打开，请前往对应端口。",{[port]:r.spec||r.name});
      }
      return r;
    }
  }

  function bindWelcome(){
    const $w=(s)=>document.querySelector(s);
    const openExisting = async ()=>{
      if (!await flushPatches()) return;
      toast("请在系统窗口中选择工程 JSON 或 MCP 文件…");
      try{
        const picked=await api("/api/pick_json",{select_only:true});
        if(picked.cancelled) return;
        const r=await requestProject("project/open",{path:picked.path,picker:true});
        if(!r || r.opened_port) return;
        if(!r.ok){
          if(String(r.error||"").includes("cancelled")){ toast("已取消"); return; }
          throw new Error(r.error||"未选择文件");
        }
        const message=r.imported_mcp ? "已从 MCP 生成工程 JSON：" : "已打开项目：";
        toast(r.import_notes?.length
          ? message+(r.name||"")+"（"+r.import_notes[0]+"）"
          : message+(r.name||""));
        await refresh(true);
      }catch(e){
        if(String(e.message).includes("cancelled")||String(e.message).includes("取消")) toast("已取消");
        else toast(e.message,true);
      }
    };
    const wlOpen=$w("#wl-open"), wlNew=$w("#wl-new"), back=$w("#wl-return");
    const open=$w("#btn-project"), menu=$w("#project-menu");
    let createFromOpenId = null;
    const pickProject=async()=>{
      if(open.disabled) return;
      wlOpen.disabled=open.disabled=true;
      try { await openExisting(); }
      finally { wlOpen.disabled=open.disabled=false; }
    };
    wlOpen.onclick=pickProject;
    open.onclick=()=>{ menu.open=false; return pickProject(); };
    $w("#btn-check-mcp").onclick=async()=>{
      menu.open=false;
      const openId=openedProjectId;
      if (await flushPatches() && openId && openId===openedProjectId) {
        await openMcpSyncDialog(openId);
      }
    };
    const form=$w("#wl-new-form"), folder=$w("#wl-parent"), name=$w("#wl-name");
    const browse=$w("#wl-browse"), cancel=$w("#wl-cancel"), create=$w("#wl-create");
    const updateCreate=()=>{ create.disabled=browse.disabled || !folder.value || !name.value.trim(); };
    const setPending=pending=>{
      wlNew.disabled=wlOpen.disabled=browse.disabled=cancel.disabled=back.disabled=pending;
      updateCreate();
    };
    browse.onclick=async()=>{
      setPending(true);
      try{
        const r=await api("/api/pick_dir",{});
        if(!r.cancelled){ folder.value=r.folder; name.focus(); }
      }catch(e){
        toast(e.message,true);
      }finally{
        setPending(false);
      }
    };
    wlNew.onclick=()=>{
      form.hidden=false;
      wlNew.setAttribute("aria-expanded","true");
      (folder.value ? name : browse).focus();
    };
    const closeNew=()=>{
      form.reset();
      form.hidden=true;
      wlNew.setAttribute("aria-expanded","false");
      updateCreate();
    };
    $w("#btn-new-project").onclick=()=>{
      menu.open=false;
      createFromOpenId=openedProjectId;
      back.hidden=false;
      document.body.classList.add("creating-project");
      wlNew.click();
    };
    back.onclick=()=>{
      closeNew();
      back.hidden=true;
      document.body.classList.remove("creating-project");
      menu.querySelector("summary").focus();
    };
    cancel.onclick=()=>{
      if (!back.hidden) { back.click(); return; }
      createFromOpenId=null;
      closeNew();
      wlNew.focus();
    };
    name.oninput=updateCreate;
    form.onsubmit=async e=>{
      e.preventDefault();
      if(create.disabled) return;
      setPending(true);
      try{
        if (!await flushPatches()) { setPending(false); return; }
        const r=await requestProject("project/create",{
          parent:folder.value, name:name.value.trim(), expect_open_id:back.hidden ? null : createFromOpenId,
          resolution:$w("#wl-resolution").value.split(",").map(Number),
        });
        if(!r || r.opened_port){
          setPending(false);
          if(r?.opened_port) cancel.click();
          return;
        }
        const check=r.builtin_vars_check;
        toast("已创建项目："+r.name
          + (check ? (check.ok ? "（初始变量核对通过）" : "（初始变量不一致，请检查）") : ""));
        setTimeout(()=>location.reload(),700);
      }catch(e){
        toast(e.message,true);
        setPending(false);
      }
    };
    const recent=$w("#wl-recent"), recentList=$w("#wl-recent-list"), clearRecent=$w("#wl-clear-recent");
    const renderRecent=list=>{
      recent.hidden=!list.length;
      recentList.innerHTML=list.slice(0,8).map(p=>{
        const nm=String(p).split(/[\\/]/).pop().replace(/\.json$/i, "");
        return `<div class="wl-recent-row">
          <button class="wl-recent-item" data-open="${esc(p)}" title="${esc(p)}">
            <span class="wl-recent-name">${esc(nm)}</span>
            <span class="wl-recent-path">${esc(p)}</span>
          </button>
          <button data-remove="${esc(p)}" aria-label="移除 ${esc(p)} 的最近记录">移除</button>
        </div>`;
      }).join("");
    };
    const clearRecords=async body=>{
      const buttons=recent.querySelectorAll("button");
      buttons.forEach(button=>button.disabled=true);
      try{
        const r=await api("/api/projects/clear_recent",body);
        renderRecent(r.list);
        (recent.hidden ? wlNew : clearRecent).focus();
      }catch(e){ toast(e.message,true); }
      finally{ buttons.forEach(button=>button.disabled=false); }
    };
    clearRecent.onclick=async()=>{
      if(await confirmModal("清空最近项目记录？")) await clearRecords({});
    };
    recentList.onclick=async e=>{
      const button=e.target.closest("button");
      if(!button || button.disabled) return;
      if(button.dataset.remove){ await clearRecords({path:button.dataset.remove}); return; }
      try{
        if (!await flushPatches()) return;
        const result=await requestProject("project/open",{path:button.dataset.open});
        if(result && !result.opened_port) location.reload();
      }catch(e){ toast(e.message,true); }
    };
    api("/api/projects").then(r=>renderRecent(r.list||[])).catch(e=>toast(e.message,true));
  }
  let patchTimer=null, patchQueue=[], sending=null;
let ASSETS=[], ASSET_ITEMS=[], ASSETS_DIR="";  // 素材：文件名列表 / 带来源明细 / 根目录
async function loadAssets(){
  try{
    const r=await api("/api/assets");
    if(r.ok){ ASSETS=r.files||[]; ASSET_ITEMS=r.items||[]; ASSETS_DIR=r.dir||""; }
    if(project&&selected) renderInspector();
  }catch(e){
    // 诊断：把失败原因挂到 title，便于排查（不弹窗打扰）
    document.title='loadAssets-ERR: '+(e&&e.message||e);
  }
}
  let selWin="";  // 目录树光标选中的窗口（只高亮，不代表已打开）
  function commit(obj, immediate=false) {
    const previous = patchQueue.at(-1);
    if (previous?.op === obj.op && ["set","set_group_member"].includes(obj.op) && previous.window === obj.window &&
        previous.control === obj.control && previous.path === obj.path &&
        String(previous.member_path) === String(obj.member_path)) patchQueue.pop();
    if (previous?.op === "batch" && obj.op === "batch" && obj.merge && previous.merge === obj.merge) patchQueue.pop();
    patchQueue.push({...obj,expect_open_id:openedProjectId});
    setStatus("保存中…"); clearTimeout(patchTimer);
    if (immediate) return flushPatches();
    patchTimer = setTimeout(flushPatches, 250);
  }
  async function flushPatches() {
    clearTimeout(patchTimer);
    if (sending) return sending;
    if (!patchQueue.length) return true;
    sending = (async () => {
      let failed = false;
      try {
        while(patchQueue.length){
          const o = patchQueue.shift();
          const r = await api("/api/patch", {...o, expect_revision:revision}, {allowFail:true});
          if (r && r.revision !== undefined) revision = r.revision;
          if (!r?.ok) {
            if(r?.project_changed){
              patchQueue=[];
              await refresh(true);
              toast(r.error,true);
              return false;
            }
            const error = r?.error || "保存失败";
            if (r?.expect !== undefined) throw new Error(error);
            failed = true;
            toast(error, true);
            continue;
          }
          if (o.segmentReceipt && curWin === o.window && selected === o.control) toast(o.segmentReceipt);
        }
        const fresh=await api("/api/project");
        if(fresh.open_id!==openedProjectId){
          patchQueue=[];
          await refresh(true);
          return false;
        }
        if (patchQueue.length) return !failed;
        project=fresh.spec; revision=fresh.revision;
        windowDisplay=fresh.window_display || windowDisplay;
        setMcpPending(fresh.mcp_pending);
        $("#rev").textContent="rev "+revision;
        setStatus(failed ? "部分修改未保存" : "已保存", failed);
        if(failed) renderInspector();
        else $$("#inspector [data-preview-hint]").forEach(hint=>hint.refreshPreview?.());
        if (!dragging) { renderCanvas(); renderTree(); renderState(); renderTabbar(); }
        return !failed;
      } catch(e){
        if(String(e.message).includes("revision")){ patchQueue = []; toast("工程JSON已被外部修改，已重载",true); await refresh(true); }
        else { setStatus("保存失败",true); toast(e.message,true); }
        return false;
      }
    })();
    let result;
    try { result = await sending; }
    finally { sending = null; }
    return patchQueue.length ? (await flushPatches()) && result : result;
  }
  // 乐观本地更新：先把值写进内存 project，画布/面板立即反映；防抖后再以服务器回拉为准。
  function applyLocal(win,ctl,path,value,memberPath){
    const w=project?.windows.find(x=>x.name===win); if(!w) return;
    if(!ctl){ w[path]=value; return; }          // 窗口级字段（control 为空）
    const root=w.controls.find(x=>x.name===ctl);
    const c=memberPath ? memberPath.reduce((item,index)=>item?.nativeChildren?.[index],root) : root;
    if(!c || c.kind==="外挂构件") return;
    if(path.includes(".")){
      const [a,b]=path.split(".");
      if(Array.isArray(c[a])){ const arr=[...(c[a]||[])]; arr[+b]=value; c[a]=arr; }
      else { const o={...(c[a]||{})}; o[b]=value; c[a]=o; }
    } else {
      c[path]=value;
    }
  }
  function setProp(win,ctl,path,value,immediate=false,segmentReceipt,memberPath){
    // 字号定稿（2026-11-22 设计要求）：不允许空字号，没指定用默认 14
    if (path === "fontSize" && (value === null || value === "" || value === 0 || value === "0")) value = 14;
    applyLocal(win,ctl,path,value,memberPath);
    return commit({op:memberPath ? "set_group_member" : "set",window:win,control:ctl,path,value,segmentReceipt,member_path:memberPath},immediate);
  }

  // ---------- 公共窗口 / 状态 ----------
  function curWindowObj(){ return project?.windows.find(w=>w.name===curWin); }
  function curCtl(){ const w=curWindowObj(); return w?.controls.find(c=>c.name===selected); }
  // 画布控件 = 引用的公共窗口控件（垫底，不可选）+ 本窗口控件（2026-11-21 设计要求：
  // 窗口没有“公共窗口”属性，靠「公共窗口」下拉 refWindow 指定谁垫在底层）
  function refWindowOf(win){
    return win?.refWindow ? project?.windows.find(w => w.name === win.refWindow && w.name !== win.name) : null;
  }
  function canReferenceWindow(host, target, windows){
    const refs = new Map(windows.map(w => [w.name, w.refWindow]));
    const seen = new Set([host]);
    while (target) {
      if (seen.has(target) || !refs.has(target)) return false;
      seen.add(target);
      target = refs.get(target);
    }
    return true;
  }
  function controlsFor(win){
    if(!win) return [];
    const out=[];
    const ref=refWindowOf(win);
    if(ref) out.push(...ref.controls.map(c=>({...c,_pub:true})));
    out.push(...win.controls);
    return out;
  }
  // 状态语义（设计要求义）：标准按钮 抬起=S0 / 按下=S1；动画显示/按钮=按分段点(states)个数。
  // 状态来自控件自身，不按变量取值。stateCount 给画布工具栏用。
  function nativeBrushOptions(controls){
    const options=new Map();
    function visit({nativeBrush:brush, nativeChildren}){
      if (nativeChildren) nativeChildren.forEach(visit);
      if(!brush || !Number.isSafeInteger(brush.equals) || !Array.isArray(brush.colors) || brush.colors.length!==2) return;
      if(!options.has(brush.variable)) options.set(brush.variable,new Set());
      options.get(brush.variable).add(brush.equals);
    }
    controls.forEach(visit);
    return options;
  }
  function stateCount(win){
    if(!win) return 1;
    const list=controlsFor(win);
    let max=1;
    for(const c of list){
      if(c.kind==="标准按钮") max=Math.max(max,2);
      else if(["动画按钮","动画显示"].includes(c.kind) && (c.states||[]).length>1) max=Math.max(max,c.states.length);
    }
    for(const options of nativeBrushOptions(list).values()) max=Math.max(max,options.size);
    return max;
  }
  // 当前状态下控件显示什么：只覆盖 text/color/fill/image（旧版权威），绝不覆盖 kind 等
  // 控件级状态（2026-11-21 设计要求）：面板的 S0/S1 切换只用于编辑该控件的状态属性，
  // 不与窗口状态（画布/状态页）同步。标准按钮→up/down，动画类→states[i]。
  let ctlState = 0;
  function standardButtonText(control, pressed){
    const base=control.text??"";
    const state=pressed ? control.down : control.up;
    if(control.up?.text!=null || control.down?.text!=null) return state?.text??base;
    return base.includes("/") ? base.split("/")[pressed?1:0].trim() : base;
  }
  function ctlStateOf(c, editState=ctlState){
    if(!c) return c;
    const si = Math.max(0, Math.min(editState, c.kind==="标准按钮"?1:Math.max(0,(c.states||[]).length-1)));
    if(c.kind==="标准按钮"){
      const up=si===0;
      const s=up?(c.up||{}):(c.down||{});
      const text=standardButtonText(c,!up);
      const stImg = up ? (c.up?.image) : (c.down?.image);
      const image = Object.prototype.hasOwnProperty.call(s,"image")?stImg:imageForState(c,si);
      const color = s.color ?? c.color;
      const fill  = (Object.prototype.hasOwnProperty.call(s,"fill")?s.fill:c.fill);
      return {...c, text, color, fill, image,
              align: s.align ?? c.align, valign: s.valign ?? c.valign,
              fontSize: s.fontSize ?? c.fontSize, border: Object.prototype.hasOwnProperty.call(s,"border")?s.border:c.border};
    }
    const list=["动画按钮","动画显示"].includes(c.kind)?(c.states||[]):[];
    if(list.length>1){
      const s=list[Math.min(si,list.length-1)]||{};
      const image = Object.prototype.hasOwnProperty.call(s,"image") ? imageForState(s,0) : imageForState(c,si);
      return {...c, text:s.text??c.text, color:s.color??c.color, fill:(Object.prototype.hasOwnProperty.call(s,"fill")?s.fill:c.fill), image,
              align: s.align ?? c.align, valign: s.valign ?? c.valign,
              fontSize: s.fontSize ?? c.fontSize, border: Object.prototype.hasOwnProperty.call(s,"border")?s.border:c.border};
    }
    return {...c, image:imageForState(c,si)};
  }
  function stateOf(c,index=stateIndex){
    if(!c) return c;
    if(c.kind==="标准按钮"){
      const up=index===0;
      const s=up?(c.up||{}):(c.down||{});
      const text=standardButtonText(c,!up);
      // 图片按状态取：数组 [抬起,按下]；up/down 子对象优先
      const stImg = up ? (c.up?.image) : (c.down?.image);
      const image = Object.prototype.hasOwnProperty.call(s,"image")?stImg:imageForState(c,index);
      // 颜色/填充同样按状态取（原逻辑按下态误读 up 的值）
      const color = s.color ?? c.color;
      const fill  = (Object.prototype.hasOwnProperty.call(s,"fill")?s.fill:c.fill);
      return {...c, text, color, fill, image,
              align: s.align ?? c.align, valign: s.valign ?? c.valign,
              fontSize: s.fontSize ?? c.fontSize, border: Object.prototype.hasOwnProperty.call(s,"border")?s.border:c.border,
              _btnState: up ? "up" : "down"};
    }
    const list=["动画按钮","动画显示"].includes(c.kind)?(c.states||[]):[];
    if(list.length>1){
      // 2026-11-22 设计要求正解：窗口状态栏（stateIndex）全局控制画布显示，对整个窗口显示区域生效；
      // 构件参数状态 ctlState 只管属性面板编辑目标，绝不反向改变画布显示。
      const s=list[Math.min(index,list.length-1)]||{};
      const image = Object.prototype.hasOwnProperty.call(s,"image") ? imageForState(s,0) : imageForState(c,index);
      return {...c, text:s.text??c.text, color:s.color??c.color, fill:(Object.prototype.hasOwnProperty.call(s,"fill")?s.fill:c.fill), image,
              align: s.align ?? c.align, valign: s.valign ?? c.valign,
              fontSize: s.fontSize ?? c.fontSize, border: Object.prototype.hasOwnProperty.call(s,"border")?s.border:c.border};
    }
    return {...c, image:imageForState(c,index)};
  }
  function setState(i){ const max=stateCount(curWindowObj()); stateIndex=Math.max(0,Math.min(max-1,i)); renderState(); renderCanvas(); renderInspector(); }

  function renderAll(){ renderTabbar(); renderTree();
    if($("#side-vars") && !$("#side-vars").classList.contains("hidden")) renderVars(); renderPalette(); renderState(); renderCanvas(); renderInspector();
    realtime.render();
  }
  function renderProjectResolution(){
    const [width,height]=project.project?.resolution || project.windows.find(w=>!w.child)?.size || [1024,600];
    const badge=$("#project-resolution");
    badge.textContent=`${width} × ${height}`;
    badge.title="工程分辨率";
    badge.hidden=false;
  }
  // 顶部窗口标签栏（多窗口同时打开，参考原厂；2026-11-24 浏览器式页签 + ＋新建窗口）
  const WINDOW_COLLATOR=new Intl.Collator('en',{numeric:true,sensitivity:'base'});
  function compareWindowNames(a,b){ return WINDOW_COLLATOR.compare(a,b); }
  function orderedWindows(windows=project?.windows||[], settings=windowDisplay){
    if(!["asc","desc"].includes(settings.mode)) return [...windows];
    const direction=settings.mode==="desc" ? -1 : 1;
    return [...windows].sort((a,b)=>direction*compareWindowNames(a.name,b.name));
  }
  function renderWindowOrdering(){
    const menu=$("#window-order");
    const buttons=$$("#window-order [data-order]");
    for(const button of buttons){
      const active=button.dataset.order===windowDisplay.mode;
      button.setAttribute("aria-pressed",String(active));
      if(active) menu.querySelector("summary").title="窗口排序 · "+button.textContent;
      button.onclick=async()=>{
        menu.open=false;
        if(active) return;
        const openId=openedProjectId;
        buttons.forEach(item=>item.disabled=true);
        try {
          if(!await flushPatches() || openId!==openedProjectId) return;
          const result=await api("/api/window_display_order",{mode:button.dataset.order,expect_open_id:openId});
          if(openId!==openedProjectId) return;
          windowDisplay=result.window_display;
          renderTree();
          renderTabbar();
          revealSelectedWindow();
          $("#tabbar .wtab.active")?.scrollIntoView({block:"nearest",inline:"nearest"});
        } catch(error) {
          toast(error.message,true);
        } finally {
          buttons.forEach(item=>item.disabled=false);
        }
      };
    }
  }
  function inspectorWindowObj(){ return project?.windows.find(w=>w.name===selWin)||curWindowObj(); }
  function renderTabbar(){
    const bar=$("#tabbar");
    const previousWindow=bar.querySelector(".wtab.active")?.dataset.win;
    const startName=((project.project||{}).startWindow)||"";
    const opened=new Set(openTabs);
    openTabs=orderedWindows().map(window=>window.name).filter(name=>opened.has(name));
    bar.innerHTML=openTabs.map(name=>{
      const active=name===curWin;
      const star=name===startName?'<span class="wtab-star" title="启动窗口">★</span>':"";
      return `<div class="wtab ${active?"active":""}" data-win="${esc(name)}">
        <button type="button" class="wtab-open" aria-current="${active}" title="${esc(name)}">
          <svg class="tool-icon" aria-hidden="true"><use href="#icon-window"></use></svg><span class="wtab-name">${esc(name)}</span>${star}
        </button>
        ${openTabs.length>1?`<button type="button" class="wtab-x" aria-label="关闭 ${esc(name)}" title="关闭窗口">×</button>`:""}
      </div>`;
    }).join("");
    if(previousWindow!==curWin) bar.querySelector(".wtab.active")?.scrollIntoView({block:"nearest",inline:"nearest"});
    $$(".wtab").forEach(el=>el.onclick=(e)=>{
      const name=el.dataset.win;
      if(e.target.classList.contains("wtab-x")){
        const i=openTabs.indexOf(name); if(i>=0) openTabs.splice(i,1);
        if(curWin===name){
          stateByWin[name]=stateIndex;
          curWin=openTabs[Math.min(i,openTabs.length-1)]||"";
          stateIndex=stateByWin[curWin]||0;
          selWin=curWin;
        }
        if(selWin===name) selWin=curWin;
        setSelection(); renderAll(); revealSelectedWindow(); return;
      }
      openWindowTab(name);
    });
    // 右键窗口标题（页签）：与目录树同一套菜单（删除窗口 / 设为启动窗口 等）
    $$(".wtab").forEach(el=>el.oncontextmenu=(e)=>{
      e.preventDefault();
      showWinMenu(e.clientX, e.clientY, el.dataset.win);
    });
  }
  // 打开（或切换）一个窗口标签
  function openWindowTab(name){
    if(!project.windows.some(w=>w.name===name)) return;
    // 新打开的窗口保持折叠（设计要求规则：先打开，再双击才展开）
    if(!openTabs.includes(name)){ openTabs.push(name); collapsed.add(name); }
    if(curWin!==name){ stateByWin[curWin]=stateIndex; curWin=name; stateIndex=stateByWin[name]||0; }
    setSelection();
    selWin=name;
    if(document.body.classList.contains("mode-vars")) $("#view-user").click();
    renderAll();
    revealSelectedWindow();
  }
  function revealSelectedWindow(){
    $("#tree .tw-head.cur")?.scrollIntoView({block:"nearest", inline:"nearest"});
  }
  const conditionPreviews = new Map();
  function visibilityForPreview(control){
    const visibility=Object.hasOwn(control,"visibility") ? control.visibility : control.visible ?? control.visibleVar;
    if(visibility?.enabled===false) return null;
    const expression=(typeof visibility==="string" ? visibility : visibility?.expression)?.trim();
    if(!expression) return null;
    return {expression, inverted:Number(visibility?.mode ?? control.visibleMode)===1};
  }
  function previewExpressions(controls){
    const expressions=new Set();
    function visit(control){
      const condition=visibilityForPreview(control);
      if(condition) expressions.add(condition.expression);
      control.nativeChildren?.forEach(visit);
    }
    controls.forEach(visit);
    return [...expressions];
  }
  function openConditionPreview(){
    const name=curWin, openId=openedProjectId;
    const expressions=previewExpressions(controlsFor(curWindowObj()));
    if(!expressions.length) return;
    const current=conditionPreviews.get(name);
    const dialog=$("#condition-dialog"), list=$("#condition-list");
    list.innerHTML=expressions.map((expression,i)=>
      `<label><input type="checkbox" value="${i}" ${current?.has(expression)?"checked":""}><span>${esc(expression)}</span></label>`).join("");
    dialog.returnValue="";
    dialog.onclose=()=>{
      if(openId!==openedProjectId || name!==curWin) return;
      if(dialog.returnValue==="apply"){
        conditionPreviews.set(name,new Set([...list.querySelectorAll("input:checked")].map(input=>expressions[Number(input.value)])));
      }else if(dialog.returnValue==="reset"){
        conditionPreviews.delete(name);
      }
      renderState();
      renderCanvas();
    };
    dialog.showModal();
  }
  function renderState(){
    const max=stateCount(curWindowObj());
    if(stateIndex>=max) stateIndex=max-1;
    const first = Math.min(Math.max(0, stateIndex - 2), Math.max(0, max - 3));
    $("#state-btns").innerHTML=Array.from({length:3},(_,offset)=>{
      const i=first+offset, active=i===stateIndex;
      return `<button type="button" class="state-btn ${active?"active":""}" aria-pressed="${active}" data-state="${i}" ${i>=max?"disabled":""}>S${i}</button>`;
    }).join("");
    $("#state-prev").disabled=stateIndex===0;
    $("#state-next").disabled=stateIndex===max-1;
    const conditions=$("#condition-preview");
    conditions.hidden=!previewExpressions(controlsFor(curWindowObj())).length;
    conditions.setAttribute("aria-pressed",String(conditionPreviews.has(curWin)));
    $$("#state-btns .state-btn").forEach(b=>b.onclick=()=>{
      setState(+b.dataset.state);
      $(`#state-btns [data-state="${b.dataset.state}"]`)?.focus();
    });
  }
  // ---------- 变量面板（A 线第 5 步：变量规划） ----------
  function renderVars(){
    const list=$("#var-list"); if(!list) return;
    const vars=project.variables||[];
    $("#var-count").textContent=`（共 ${vars.length} 个内部变量）`;
    list.innerHTML = vars.length ? vars.map(v=>{
      return `<div class="var-row" data-var="${esc(v.name)}">
        <input class="v-name" value="${esc(v.name)}" readonly title="${esc(v.name)}${v.desc?"｜"+esc(v.desc):""}">
        <span class="v-type">${esc(v.type||"整数")}${isGroupVar(v)?" · 组":""}</span>
        <input class="v-init" value="${esc(v.init??"")}" title="初值">
        <button type="button" class="v-del" data-vdel="${esc(v.name)}" title="删除变量">✕</button>
      </div>`;
    }).join("") : '<div class="hint" style="padding:6px 0">暂无变量。所有变量均为内部变量。</div>';
    // 初值编辑
    list.querySelectorAll(".var-row").forEach(row=>{
      const name=row.dataset.var;
      const init=row.querySelector(".v-init");
      if(init) init.onchange=async()=>{
        const raw=init.value.trim();
        const val=(raw===""||isNaN(Number(raw)))?raw:Number(raw);
        const r=await api("/api/patch",{op:"set_var",name,path:"init",value:val,expect_revision:revision});
        if(r.ok){ revision=r.revision; } else toast(r.error,true);
      };
    });
    // 删除
    list.querySelectorAll("[data-vdel]").forEach(b=>b.onclick=async()=>{
      const name=b.dataset.vdel;
      const r0=await api("/api/patch",{op:"del_var",name,expect_revision:revision});
      if(r0.ok){ revision=r0.revision; await refresh(true); return; }
      if(!confirm(`${r0.error}\n\n仍要强制删除？`)) return;
      const r1=await api("/api/patch",{op:"del_var",name,expect_revision:revision,force:true});
      if(r1.ok){ revision=r1.revision; await refresh(true); } else toast(r1.error,true);
    });
  }

  // ===== 2026-11-24 设计要求：浏览器分两大区 =====
  // 用户窗口（画布/构件，原三栏） / 实时数据（全屏变量工作区，隐藏画布与构件属性）
  const isGroupVar = v => v && (v.type === "组对象" || v.kind === 0xffffffff);
  const GROUP_SAVE_DEFAULTS = {save_flag:0, save_period:0, save_space:2000, save_space_on:0};
  const realtime = window.createRealtimeWorkspace({
    read: () => ({variables:project?.variables, revision, openId:openedProjectId}),
    api, refresh:() => refresh(true,"已保存"), checkName:varNameError, esc, notify:toast, setStatus, uiScale,
    isComposing:() => composing, createVariable:openVariableCreate,
    acceptRevision: (value, openId) => { if (openId === openedProjectId) revision = value; },
  });

  function bindAreaTabs(){
    $$("#area-tabs .area-tab").forEach(button => {
      button.onclick = () => {
        const isVars = button.dataset.area === "vars";
        $$("#area-tabs .area-tab").forEach(tab => {
          tab.classList.toggle("cur", tab === button);
          tab.setAttribute("aria-pressed", tab === button);
        });
        document.body.classList.toggle("mode-vars", isVars);
        $("#vars-workarea").classList.toggle("hidden", !isVars);
        $("#canvas-tools").hidden=isVars;
        $("#vars-tools").hidden=!isVars;
        $("#workspace-status").hidden=isVars;
        $("#vw-selection").hidden=!isVars;
        renderTree();
        if (isVars) { realtime.render(); realtime.refreshIds(); }
        else { renderCanvas(); renderInspector(); }
      };
    });
  }

  function bindVarAdd(){
    const btn=$("#var-add-btn"); if(!btn) return;
    btn.onclick=async()=>{
      const name=($("#var-name").value||"").trim();
      if(!name){ toast("先填变量名",true); return; }
      const initRaw=($("#var-init").value||"0").trim();
      const typ=$("#var-type").value;
      const obj={name, type:typ,
                 init:(initRaw===""?(0):(isNaN(Number(initRaw))?initRaw:Number(initRaw)))};
      if(typ==="组对象"){ obj.members=[]; obj.save={...GROUP_SAVE_DEFAULTS}; }
      const r=await api("/api/patch",{op:"add_var",var_obj:obj,expect_revision:revision});
      if(r.ok){
        revision=r.revision;
        $("#var-name").value=""; $("#var-init").value="0";
        await refresh(true);
        toast(`已新增变量：${name}`);
      } else toast(r.error,true);
    };
  }

  function bindSideTabs(){
    $$(".side-tab").forEach(b=>b.onclick=()=>{
      $$(".side-tab").forEach(x=>x.classList.toggle("cur",x===b));
      const isVars=b.dataset.side==="vars";
      $("#side-tree").classList.toggle("hidden",isVars);
      $("#side-vars").classList.toggle("hidden",!isVars);
      if(isVars) renderVars();
    });
  }

  // ---------- 窗口管理：右键菜单 / 新建 ----------
  // 右键窗口标题（目录树 / 页签）→ 打开窗口 / 重命名 / 设为启动窗口 / 删除窗口（2026-11-21 设计要求：无公共窗口项）
  function showWinMenu(x,y,name){
    document.querySelectorAll(".ctx-menu").forEach(m=>m.remove());
    const w=(project.windows||[]).find(o=>o.name===name)||{};
    const isStart=(((project.project||{}).startWindow)||"")===name;
    const menu=document.createElement("div");
    menu.className="ctx-menu";

    menu.innerHTML=`
      <div class="ctx-item" data-act="new">新建窗口…</div>
      <div class="ctx-item" data-act="open">打开窗口</div>
      <div class="ctx-item" data-act="rename">重命名…</div>
      <div class="ctx-item ${isStart?"disabled":""}" data-act="start">${isStart?"★ 当前启动窗口":"设为启动窗口"}</div>
      <div class="ctx-sep"></div>
      <div class="ctx-item danger" data-act="del">删除窗口</div>`;
    document.body.appendChild(menu);
    const bounds=menu.getBoundingClientRect();
    menu.style.left=Math.max(0,Math.min(x,window.innerWidth-bounds.width))/uiScale+"px";
    menu.style.top=Math.max(0,Math.min(y,window.innerHeight-bounds.height))/uiScale+"px";
    const close=()=>menu.remove();
    menu.querySelectorAll(".ctx-item").forEach(it=>it.onclick=async()=>{
      const act=it.dataset.act; close();
      if(act==="new"){ $("#btn-add-win").click(); return; }
      if(act==="open"){ openWindowTab(name); return; }
      if(act==="rename"){
        const nn=(prompt("新窗口名（例：A07_趋势曲线）",name)||"").trim();
        if(!nn||nn===name) return;
        await renameWindow(name,nn);
        return;
      }
      if(act==="start"){
        if(isStart) return;
        await setStartWindow(name);
        return;
      }
      if(act==="del"){ await delWindow(name); }
    });
    setTimeout(()=>document.addEventListener("click",close,{once:true}),0);
  }

  // ---------- 导出前校验（对齐 MCGS 原生「组态结果检查」F4）----------
  function checkRows(type, messages) {
    const label = {normal:"正常", suggestion:"建议", warning:"提醒", error:"错误"}[type];
    return messages.map(message => `<div class="diff-row check-row check-row--${type}"><span class="diff-tag">${label}</span><span>${esc(message)}</span></div>`).join("");
  }

  function showCheckResult(r) {
    // 2026-11-24 设计要求：检查改为居中弹窗（UI 参考导出 MCP 弹窗）
    const errs = r.errors || [], warns = r.warnings || [], missing = r.missing_vars || [];
    const mask = document.createElement("div");
    mask.className = "modal-mask";
    let body = errs.length || missing.length ? checkRows("error", errs) : checkRows("normal", ["工程检查通过"]);
    if (missing.length) {
      body += `<div class="eg-group"><div class="eg-title">${checkRows("error", [`有 ${missing.length} 个变量未定义，可在下方创建`])}</div><div class="eg-body">`
        + missing.map(x => vcCreateRowHtml(x.name,x.allowed_types??scalarVariables)
          + `<div class="hint" style="padding-left:8px">${esc((x.places || []).slice(0, 3).join("；"))}</div>`).join("")
        + `</div></div>`;
    }
    body += checkRows("warning", warns) + checkRows("suggestion", r.suggestions || []);
    mask.innerHTML = `<div class="modal-box" style="width:600px;max-height:86vh;display:flex;flex-direction:column">
      <div class="mb-title">组态结果检查</div>
      <div class="mb-body" style="overflow:auto">${body}</div>
      <div class="mb-actions"><button class="mb-cancel">关闭</button></div></div>`;
    document.body.appendChild(mask);
    mask.querySelector(".mb-cancel").onclick = () => mask.remove();
    mask.onclick = e => { if (e.target === mask) mask.remove(); };
    bindCreateRows(mask);
  }
  async function runValidate(interactive){
    const r = await api("/api/validate", {});
    if (!r.ok) { toast("校验失败：" + (r.error || ""), true); return false; }
    const errs = r.errors || [], missing = r.missing_vars || [];
    if (!interactive) return errs.length === 0 && missing.length === 0;
    showCheckResult(r);
    return errs.length === 0 && missing.length === 0;
  }
  function bindValidate(){
    const b = $("#btn-validate");
    if (b) b.onclick = () => runValidate(true);
  }

  function bindWinAdd(){
    const b=$("#btn-add-win"); if(!b) return;
    b.onclick=async()=>{
      const nm=(prompt("新窗口名（例：A07_趋势曲线；序号按现有递增）",project.windows.length ? "" : "A00_主界面")||"").trim();
      if(!nm) return;
      if((project.windows||[]).some(w=>w.name===nm)){ toast("窗口名已存在",true); return; }
      const [W,H]=(project.project&&project.project.resolution)||[1024,600];
      // 新建窗口默认（2026-11-21 设计要求）：标准窗口；背景色默认 192,192,192；不引用其他窗口
      const obj={name:nm, type:"标准窗口", size:[W,H], bg:[192,192,192],
                 child:false, childMode:1, refWindow:"", controls:[]};
      const r=await api("/api/patch",{op:"add_window",window_obj:obj,expect_revision:revision});
      if(r.ok){ revision=r.revision; await refresh(true); openWindowTab(nm); toast("已新建窗口："+nm); }
      else toast(r.error,true);
    };
  }

  function renderTree(){
    const t=$("#tree");
    renderWindowOrdering();
    const startName=((project.project||{}).startWindow)||"";
    const inVars=document.body.classList.contains("mode-vars");
    t.innerHTML=orderedWindows().map(w=>{
      const windowSelected=!inVars && !selectedNames.length && w.name===(selWin||curWin);
      const isOpened=openTabs.includes(w.name);
      // 未打开的窗口一律折叠（硬保护，不允许展开看构件）
      const open=isOpened && !collapsed.has(w.name);
      const startTag=w.name===startName?'<span class="badge start" title="启动窗口">★ 启动</span>':"";
      const childTag=w.child?'<span class="badge" title="子窗口">子</span>':"";
      return `<div class="tree-win">
        <div class="tw-head ${windowSelected?"cur":""} ${isOpened?"opened":""}" data-win="${esc(w.name)}">
          <span class="tw-fold ${isOpened?"":"locked"}" title="${isOpened?(open?"点击折叠":"点击展开"):"双击打开窗口"}">${isOpened?(open?"▾":"▸"):"▹"}</span><svg class="tool-icon" aria-hidden="true"><use href="#icon-window"></use></svg><span class="tw-name" title="${esc(w.name)}">${esc(w.name)}</span>${startTag}${childTag}
        </div>
        ${open?w.controls.map(c=>`<div class="tree-ctl ${!inVars&&w.name===curWin&&selectedNames.includes(c.name)?"sel":""} ${c.locked?"ctl-locked":""}" data-win="${esc(w.name)}" data-ctl="${esc(c.name)}"><span class="tree-ctl-name" title="${esc(controlDisplayName(c))}">${esc(controlDisplayName(c))}</span>${c.kind !== "外挂构件" && !(w.editorGroups||[]).some(group=>group.includes(c.name)) ?
          `<button type="button" data-ctl-lock aria-label="${c.locked ? "解锁" : "锁定"} ${esc(c.name)}" title="${c.locked ? "解锁" : "锁定"}构件">${c.locked ? "解锁" : "锁定"}</button>` : ""}</div>`).join(""):""}
      </div>`;
    }).join("");
    $$(".tw-head").forEach(el=>{
      const nm=el.dataset.win;
      const selectWindow=()=>{
        if(inVars) return;
        selWin=nm;setSelection();
        // Keep this node alive so a second click can produce a native dblclick.
        $$(".tw-head").forEach(head=>head.classList.toggle("cur",head.dataset.win===nm));
        $$(".tree-ctl.sel").forEach(row=>row.classList.remove("sel"));
        renderInspector();renderCanvas();renderWindowOrdering();
      };
      const foldEl=el.querySelector(".tw-fold");
      if(foldEl) foldEl.onclick=(e)=>{
        e.stopPropagation();selectWindow();
        if(!openTabs.includes(nm)) return;
        collapsed.has(nm)?collapsed.delete(nm):collapsed.add(nm);renderTree();
      };
      el.onclick=(e)=>{ if(!e.target.classList.contains("tw-fold")) selectWindow(); };
      el.ondblclick=(e)=>{
        e.preventDefault();
        const alreadyCurrent=openTabs.includes(nm)&&curWin===nm;
        if(alreadyCurrent){collapsed.has(nm)?collapsed.delete(nm):collapsed.add(nm);}
        openWindowTab(nm);
      };
      el.oncontextmenu=(e)=>{
        e.preventDefault();
        showWinMenu(e.clientX, e.clientY, nm);
      };
    });
    $$(".tree-ctl").forEach(el=>el.onclick=e=>{
      if(inVars) return;
      const nm=el.dataset.win;
      const control=project.windows.find(w=>w.name===nm)?.controls.find(c=>c.name===el.dataset.ctl);
      if (!control) return;
      if (e.target.closest("[data-ctl-lock]")) {
        const locked = !control.locked;
        if (locked && nm === curWin) setSelection(selectedNames.filter(name => name !== control.name));
        commit({op:"set_lock",window:nm,control:control.name,locked},true).then(() => renderInspector());
        return;
      }
      if (!isEditableControl(control)) return;
      if(!openTabs.includes(nm)){ openTabs.push(nm); collapsed.add(nm); }
      if(curWin!==nm){ stateByWin[curWin]=stateIndex; curWin=nm; stateIndex=stateByWin[nm]||0; setSelection(); }
      selWin=nm;
      selectCtl(el.dataset.ctl, e.ctrlKey);
      renderTabbar(); renderState();
    });
  }
  // 构件默认参数（来自 skill 的 templates336：构件展示工程原厂字节）
  let COMP_DEFAULTS = { kinds: {} };
  async function loadDefaults(){
    try{
      const r = await api("/api/defaults");          // 必须 GET（第二参数存在会走 POST）
      if(r && r.ok) COMP_DEFAULTS = r;
    }catch(e){ console.warn("加载构件默认参数失败", e); }
  }
  const SYMBOL_DIRECTIONS=[["up","向上"],["right","向右"],["down","向下"],["left","向左"]];
  const isSymbol=kind=>kind==="三角形"||kind==="箭头";
  const PALETTE=[
    ["直线", "icon-control-line"],
    ["三角形", "icon-control-triangle"],
    ["箭头", "icon-control-arrow"],
    ["矩形", "icon-control-rectangle"],
    ["圆角矩形", "icon-control-rounded-rectangle"],
    ["椭圆", "icon-control-ellipse"],
    ["位图", "icon-control-bitmap"],
    ["GIF", "icon-control-gif", "暂不支持新建"],
    ["标签", "icon-control-label"],
    ["输入框", "icon-control-input"],
    ["标准按钮", "icon-control-button"],
    ["动画显示", "icon-control-animated-display"],
    ["动画按钮", "icon-control-animated-button"],
    ["组合框", "icon-control-combo"],
    ["百分比填充", "icon-control-percent"],
    ["实时曲线", "icon-control-real-trend"],
    ["历史曲线", "icon-control-history-trend"],
    ["报警条", "icon-control-alarm-bar"],
    ["报警浏览", "icon-control-alarm-browser"],
    ["存盘浏览", "icon-control-data-browser"],
    ["配方", "icon-control-recipe"],
  ];
  // 有文本属性的构件（2026-11-24 设计要求）：字体只支持宋体、文本默认加粗——统一用这份清单，
  // 新增构件若带文本必须登记到 here，否则画布不套宋体、新建不默认加粗。
  const TEXT_KINDS=["标签","标准按钮","输入框","动画按钮","动画显示","组合框","百分比填充","报警条"];
  // 2026-11-24 设计要求：报警浏览/存盘浏览进构件库、**正常可点（不再灰色禁用）**，二者只需位置与尺寸。
  const paletteIcon=id=>`<svg class="tool-icon" aria-hidden="true"><use href="#${id}"></use></svg>`;
  function renderPalette(){
    $("#palette").innerHTML =
      PALETTE.map(([kind,id,unavailable])=>{
        const label=unavailable?`${kind}（${unavailable}）`:`添加${kind}`;
        return `<button type="button" class="icon-tool" data-kind="${kind}" title="${kind}" aria-label="${label}"${unavailable?" disabled":""}>${paletteIcon(id)}</button>`;
      }).join("");
  }

  // ---------- 画布 ----------
  const isCurve=kind=>kind==="实时曲线" || kind==="历史曲线";
  const supportedCanvasKinds=new Set(PALETTE.filter(([, , unavailable])=>!unavailable).map(([kind])=>kind));

  function isUnsupportedControl(control) {
    return !supportedCanvasKinds.has(control.kind) && !control.nativeChildren?.length;
  }

  function controlDisplayName(control) {
    return isUnsupportedControl(control) ? "不支持的构件" : control.name;
  }

  function unsupportedControlRows(windows) {
    function visit(control, parents, controls) {
      if (isUnsupportedControl(control)) controls.push({name:control.name, parents});
      for (const child of control.nativeChildren || []) visit(child, [...parents, control.name], controls);
    }
    return windows.map(window => {
      const controls = [];
      for (const control of window.controls) visit(control, [], controls);
      return {name:window.name, controls};
    }).filter(window => window.controls.length);
  }

  function ctlStyle(c){
    const [x,y,w,h]=c.rect||[0,0,100,60];
    const st={left:x+"px",top:y+"px",width:w+"px",height:h+"px"};
    if(c.kind==="位图"){
      // 有图时背景透明：PNG 透明像素应透出窗口底色（与 MCGS 一致）；无图时灰底占位。
      // PNG 数据层 alpha 完整保留（上传 RGBA、导出字节原样；MCGS 官方样例位图 65% 透明像素，显示层支持 alpha）。
      st.background=firstImage(c.image)?"transparent":"#eaeef2";
    }
    else if(isCurve(c.kind)){
      // 两种默认模板共用浅灰底和灰色边线。
      st.background="#eaeaee";
      st.border="1px solid #808080";
    }
    else if(c.kind==="组合框"){
      // 组合框（2026-11-24 设计要求）：下拉区域画布预览**透明**；顶部白色显示栏（文本+▼，高度随字号）
      // 与点状虚线外框保留（外框 pen style=1 逆向自 CDrawComboBox）。
      st.background="transparent";
      st.border="1px dotted rgb(0,0,0)";
      st.overflow="hidden";
    }
    else if(c.kind==="报警条"){
      // 报警条（2026-11-24 设计要求二次纠正「填充颜色不匹配，UI 选择的是无填充」）：
      // UI 选无填充（fill=null）时画布必须**真的无填充**（透明），不能拿 MCGS 默认浅灰兜底，
      // 否则"面板选无填充、画布显示浅灰"就是颜色不匹配。
      // 边线同理：border=null → 无边线（按原生边线开关处理）。
      // 2026-11-27：报警条三色工程JSON有两套字段——colors{fill,border,text}（导出用）与
      // fill/border/color（通用）。画布优先读 colors，保证"面板配什么、画布显示什么"。
      var _cc=c.colors||{};
      st.background=!isEmpty(_cc.fill)?rgb(_cc.fill):(!isEmpty(c.fill)?rgb(c.fill):"transparent");
      st.border=!isEmpty(_cc.border)?"1px solid "+rgb(_cc.border):(!isEmpty(c.border)?"1px solid "+rgb(c.border):"none");
      if(!isEmpty(_cc.text)) st.color=rgb(_cc.text);
      st.overflow="hidden";
    }
    else if(c.kind==="百分比填充"){
      // 百分比填充（2026-11-24 逆向 CDrawSliderFill）：背景色为底、填充色按比例（画布 50% 预览）；
      // 方向由 rect 宽高决定——宽>高=横向（左→右），高>宽=纵向（下→上）。
      // 边框类型 0无/1普通/2三维（三维按凹陷渲染，对齐 MCGS）。
      // 2026-11-26：bg 无填充 → 画布透明（对齐报警条处理；罐体方案=下垫空罐图+上叠填充构件）
      st.background=c.bg===undefined?"#ffffff":(!isEmpty(c.bg)?rgb(c.bg):"transparent");
      const bt=+(c.borderType??2);
      if(bt===0){ st.border="none"; }
      else if(bt===1){ st.border="1px solid #808080"; }
      else { st.border="1px solid"; st.borderColor="#404040 #ffffff #ffffff #404040"; st.boxShadow="inset 1px 1px 0 rgba(0,0,0,0.25), inset -1px -1px 0 rgba(255,255,255,0.7)"; }
      st.overflow="hidden";
    }
    else if(c.kind==="直线"){
      // 直线 = MCGS 逻辑参数（2026-11-20 官方样例解析）：横线高 0、竖线宽 0、都非 0 是斜线，
      // 宽高可负（负=反向，bounds 不排序）。工程JSON rect 与 MCGS bounds 恒等直通，无任何转换。
      // 容器按绝对值尺寸容纳：负宽高时起点左/上移，线段由 SVG 按端点画（见 renderCanvas）。
      const [lx,ly,rw,rh]=c.rect||[0,0,100,0];
      const lw=Math.max(1,Math.min(30,+c.borderWidth||1));
      const nx=Math.min(0,rw), ny=Math.min(0,rh);
      st.left=(lx+nx)+"px"; st.top=(ly+ny)+"px";
      st.width=Math.max(Math.abs(rw),lw)+"px";
      st.height=Math.max(Math.abs(rh),lw)+"px";
      st.background="transparent";
    }
    else if(c.kind==="标准按钮"){
      // MCGS 标准按钮显示规则（2026-11-21 设计要求实证）：无背景图时渲染系统 3D 按钮外观
      // （灰底渐变 + 凸起边：上左白、下右灰），fill/pen 是属性值只保存不参与绘制；
      // 有背景图时按图显示（图自带外观，无边框无底色）。
      const img = firstImage(c.image);
      if (img) {
        st.background = "transparent";
        st.border = "none";
      } else {
        // 无背景图（2026-11-21 设计要求）：只有设了的才渲染——无填充=不画底、无边线=不画框；
        // 有边线时按立体（凸起）渲染，有填充时按纯色填充。
        st.background = !isEmpty(c.fill) ? rgb(c.fill) : "transparent";
        if (!isEmpty(c.border)) {
          // 抬起=凸起（上左亮）；按下=凹陷（上左暗）——两态立体方向相反
          const isDown = c._btnState === "down";
          st.border = "1px solid";
          st.borderColor = rgb(c.border);
          st.boxShadow = isDown
            ? "inset 1px 1px 0 rgba(0,0,0,0.30), inset -1px -1px 0 rgba(255,255,255,0.65)"
            : "inset 1px 1px 0 rgba(255,255,255,0.65), inset -1px -1px 0 rgba(0,0,0,0.30)";
        } else {
          st.border = "none";
          st.boxShadow = "none";
        }
        st.borderRadius = "0px";
      }
    }
    else if(c.kind==="圆角矩形"||c.kind==="动画按钮"){
      // 无填充=透明：A06 标准按钮是盖在底图上的透明点击热区，绝不能给默认灰底
      st.background=!isEmpty(c.fill)?rgb(c.fill):"transparent";
      // 动画类无边框（旧版规则）
      if(c.kind==="动画按钮"||c.kind==="动画显示") st.border="none";
      else st.border=borderCssStyle(c);   // 边线色+线宽（borderCss 对 v2 数组固定 1px，圆角矩形线宽会不生效）
      // 圆角语义（2026-11-20 实测）：工程JSON radius 是 MCGS/GDI RoundRect 的椭圆宽高（直径），
      // 视觉圆角半径 = radius/2；CSS border-radius 是半径语义——不除 2 会比 MCGS 大一倍。
      // 动画按钮：2026-11-22 设计要求 **方角**（默认图本身是直角），不额外加圆角；
      // 需要圆角时用 radius 属性显式指定。
      if(c.kind==="动画按钮"){
        const rr = Array.isArray(c.radius) ? (+c.radius[0]||0)/2 : 0;
        st.borderRadius = rr + "px";
      } else {
        const [rx,ry]=c.radius||[0,0];
        st.borderRadius=`${rx/2}px / ${ry/2}px`;
      }
    } else if(c.kind==="输入框"){
      // 输入框渲染对齐 MCGS 属性页（2026-11-20 设计要求）：边界类型 0无/1普通/2三维（凹陷：上左暗、下右亮），
      // 无填充=透明背景；此前 border 走 borderCssStyle（输入框无颜色语义）恒为 none。
      const bt = +(c.borderType ?? 2);
      st.background = !isEmpty(c.fill) ? rgb(c.fill) : "transparent";
      if (bt === 1) {
        st.border = "1px solid #000000";
      } else if (bt === 2) {
        st.border = "2px solid";
        st.borderColor = "#808080 #ffffff #ffffff #808080";
      } else {
        st.border = "none";
      }
    } else if(c.kind==="标签"||c.kind==="动画显示"){
      // 动画显示无边线；标签/输入框用工程JSON边线色+线型（原逻辑写死灰色导致改色不生效）
      st.background=!isEmpty(c.fill)?rgb(c.fill):"transparent";
      st.border=(c.kind==="动画显示")?"none":borderCssStyle(c);
    } else {
      st.background=!isEmpty(c.fill)?rgb(c.fill):"transparent";
      st.border=borderCssStyle(c)||"1px solid #8c959f";   // 用边线色+线宽（v2 数组也能正确显示）
      if(c.kind==="椭圆") st.borderRadius="50%";
    }
    return st;
  }
  // ---- 标尺（上/左）+ 滚动同步 ----
  function renderRulers(cw,ch){
    const hT=$("#ruler-h-ticks"), vT=$("#ruler-v-ticks");
    if(!hT||!vT) return;
    let hh="", vv="";
    const step=50, big=100;
    for(let x=0;x<=cw;x+=step){
      const px=x*zoom+8;  // +8 对应 canvas left 偏移
      const isBig=x%big===0;
      hh+=`<i style="left:${px}px;top:${isBig?10:14}px;width:1px;height:${isBig?10:6}px"></i>`;
      if(isBig) hh+=`<span style="left:${px+2}px;top:0">${x}</span>`;
    }
    for(let y=0;y<=ch;y+=step){
      const py=y*zoom+8;
      const isBig=y%big===0;
      vv+=`<i style="left:${isBig?10:14}px;top:${py}px;height:1px;width:${isBig?10:6}px"></i>`;
      if(isBig) vv+=`<span style="left:0;top:${py+1}px;writing-mode:vertical-rl">${y}</span>`;
    }
    hT.innerHTML=hh; vT.innerHTML=vv;
    syncRulerScroll();
  }
  function syncRulerScroll(){
    const wrap=$("#canvas-wrap"); if(!wrap) return;
    const h=$("#ruler-h-ticks"), v=$("#ruler-v-ticks");
    if(h) h.style.transform=`translateX(${-wrap.scrollLeft}px)`;
    if(v) v.style.transform=`translateY(${-wrap.scrollTop}px)`;
  }
  function symbolPreview(control){
    if(!isSymbol(control.kind)) return "";
    const [, , width, height]=control.rect;
    if(width<=0 || height<=0) return "";
    const triangle=control.kind==="三角形", p=(control.tipPercent??50)/100;
    const x=Math.trunc(width*p), y=Math.trunc(height*p);
    const centerX=Math.trunc(width/2), centerY=Math.trunc(height/2);
    const points=triangle ? {
      up:[[width,height],[0,height],[x,0]], right:[[0,height],[0,0],[width,y]],
      down:[[0,0],[width,0],[width-x,height]], left:[[width,0],[width,height],[0,height-y]],
    } : {
      up:[[0,height],[centerX,0],[width,height],[centerX,Math.trunc(2*height/3)]],
      right:[[0,0],[width,centerY],[0,height],[Math.trunc(width/3),centerY]],
      down:[[width,0],[centerX,height],[0,0],[centerX,Math.trunc(height/3)]],
      left:[[width,height],[0,centerY],[width,0],[Math.trunc(2*width/3),centerY]],
    };
    const direction=Object.hasOwn(points,control.direction) ? control.direction : triangle ? "up" : "right";
    const fill=Array.isArray(control.fill) ? rgb(control.fill) : "none";
    const border=Array.isArray(control.border) ? rgb(control.border) : "none";
    return `<svg aria-hidden="true" style="position:absolute;inset:0;width:100%;height:100%" viewBox="0 0 ${width} ${height}">
      <polygon points="${points[direction].map(point=>point.join(",")).join(" ")}" fill="${fill}" stroke="${border}" stroke-width="${Number(control.borderWidth)||1}"/>
      </svg>`;
  }
  function renderCanvas(){
    const w=curWindowObj();
    const [cw,ch]=w?.size||project.project.resolution;
    const canvas=$("#canvas");
    canvas.style.width=cw+"px"; canvas.style.height=ch+"px";
    canvas.style.backgroundColor=!isEmpty(w?.bg)?rgb(w.bg):"#fff";
    canvas.style.transform=`scale(${zoom})`;
    // 舞台按缩放后的真实尺寸占位 → 滚动条正常
    const stage=$("#canvas-stage");
    if(stage){ stage.style.width=(cw*zoom+16)+"px"; stage.style.height=(ch*zoom+16)+"px"; }
    renderRulers(cw,ch);
    if(!w){
      canvas.innerHTML='<p class="hint">请从窗口列表新建用户窗口。</p>';
      return;
    }
    const list=controlsFor(w);
    const conditions=conditionPreviews.get(curWin);
    const variablesByName=new Map((project.variables||[]).map(variable=>[variable.name,variable]));
    const brushValues=new Map();
    for(const [name,options] of nativeBrushOptions(list)){
      const initial=Number(variablesByName.get(name)?.init);
      const alternatives=[...options].filter(value=>value!==initial).sort((a,b)=>a-b);
      const values=Number.isFinite(initial) ? [initial,...alternatives] : alternatives;
      brushValues.set(name,values[Math.min(stateIndex,values.length-1)]);
    }
    const renderControl=(raw,z,nested=false)=>{
      if(!raw) return "";
      const visibility=conditions && visibilityForPreview(raw);
      if(visibility && conditions.has(visibility.expression)===visibility.inverted) return "";
      const value=brushValues.get(raw.binding);
      const bitState=raw.kind==="动画按钮" && raw.display_mode==="bit" && Number.isSafeInteger(value)
        ? (value >>> raw.display_bit) & 1 : stateIndex;
      let c=stateOf(raw,bitState);
      const brush=c.nativeBrush;
      if(brush && brushValues.has(brush.variable)) c={...c,fill:brush.colors[Number(brushValues.get(brush.variable)===brush.equals)]};
      if(isUnsupportedControl(c)){
        c={name:c.name, rect:c.rect, kind:"标签", text:"",
           fill:[204,204,204], border:[0,0,0], color:[0,0,0], borderWidth:1};
      }
      // camelCase → kebab-case（borderRadius → border-radius），否则 CSS 不认
      const style=ctlStyle(c);
      if(isSymbol(c.kind)) Object.assign(style,{background:"transparent",border:"none"});
      const st=Object.entries(style).map(([k,v])=>`${k.replace(/[A-Z]/g,m=>"-"+m.toLowerCase())}:${v}`).join(";");
      const displayName = `data-display-name="${esc(controlDisplayName(raw))}"`;
      const node=nested ? `class="native-child" ${displayName}` :
        `class="ctl ${raw._pub?"pub":""} ${!isEditableControl(raw)?"ctl-locked":""}" data-pub="${raw._pub?1:0}" data-name="${esc(c.name)}" ${displayName}`;
      if(isCurve(c.kind)){
        return `<div ${node} style="${st};z-index:${z}" title="${c.kind} · 组态预览">
          <div class="trend-plot" aria-hidden="true"><span>时间</span></div>
        </div>`;
      }
      if(c.kind==="存盘浏览"){
        return `<div ${node} style="${st};z-index:${z}" title="存盘浏览 · 示例数据">
          <div class="datalog-preview" aria-hidden="true">
            <table><thead><tr><th>存盘时间</th><th>变量 1</th><th>变量 2</th></tr></thead>
            <tbody>${Array.from({length:8}, (_,index)=>
              `<tr><td>08:${30 + index}:00</td><td>${(12.3 + index / 10).toFixed(2)}</td><td>${index + 1}</td></tr>`).join("")}</tbody></table>
          </div>
        </div>`;
      }
      if(c.kind==="配方"){
        return `<div ${node} style="${st};z-index:${z}" title="配方 · 示例数据">
          <div class="datalog-preview">
            <table><caption>配方示例</caption><thead><tr><th>配方名称</th><th>参数 1</th><th>参数 2</th></tr></thead>
            <tbody><tr><td>示例 A</td><td>10</td><td>20</td></tr><tr><td>示例 B</td><td>15</td><td>25</td></tr></tbody></table>
          </div>
        </div>`;
      }
      if (Array.isArray(c.nativeChildren)) {
        const [x,y,width,height]=c.rect;
        const children=c.nativeChildren.map((child,i)=>{
          if (!Array.isArray(child?.rect) || child.rect.length !== 4 || !child.rect.every(Number.isFinite)) return "";
          const [left,top,w,h]=child.rect;
          const rect=[left*width/10000,top*height/10000,w*width/10000,h*height/10000];
          return renderControl({...child,rect},i,true);
        }).join("");
        return `<div ${node} style="left:${x}px;top:${y}px;width:${width}px;height:${height}px;z-index:${z};overflow:visible">${children}</div>`;
      }
      // 对齐：水平 align(0左/1中/2右) + 垂直 valign(0上/1中/2下)，与旧版一致
      const hAl=+(c.align??1), vAl=+(c.valign??1);   // select 存进来可能是字符串，统一转数字
      const jc=hAl===0?"flex-start":hAl===2?"flex-end":"center";
      const ai=vAl===0?"flex-start":vAl===2?"flex-end":"center";
      // 标准按钮：字色属性生效（图模式下文字由控件绘制）；未设字色时回退白（深灰按钮图配白字）
      const color=c.kind==="组合框"?rgb(c.textColor||[0,0,0]):(c.kind==="标准按钮")?(!isEmpty(c.color)?rgb(c.color):"#000000"):(!isEmpty(c.color)?rgb(c.color):"#1f2d3d");      let text=c.text??"";
      // 只有这六种构件有文本属性（与 FIELD_MATRIX 的 text 一致）；矩形/圆角矩形/椭圆/位图等不渲染文本。
      // 组合框（2026-11-23 设计要求）：显示栏显示控件文本（照 MCGS 画布抄）
      if(!TEXT_KINDS.includes(c.kind)) text="";
      if(c.kind==="输入框" && c.password) text="•".repeat([...text].length);
      else if(text && ((c.kind==="标签" && outOf(c).on && outOf(c).type==="number") ||
              (c.kind==="输入框" && varKindOf((project.variables||[]).find(v=>v.name===c.inputVar))!==3))){
        const unit=c.unit??(c.kind==="输入框"?c.nativeInputUnit:c.nativeOutputUnit);
        if(unit && c.showUnit!==false && !text.endsWith(unit)) text+=unit;
      }
      // 百分比填充（2026-11-24 设计要求）：运行时按变量显示百分比文本；画布预览固定 50%；
      // 「不显示百分比填充信息」勾选后文本隐藏；文本色=color、字号=fontSize（label 通用渲染）。
      if(c.kind==="百分比填充") text = c.hidePercent ? "" : "50%";
      // 报警条（2026-11-24 设计要求）：画布预览显示"报警滚动条"文字效果（运行时为真实报警内容滚动）；
      // 用户设了文本则用用户文本；字符色=color、字号=fontSize。
      if(c.kind==="报警条") text = isEmpty(c.text) ? "报警滚动条" : c.text;
      if(isEmpty(text)) text="";
      const im=firstImage(c.image);
      const imgHtml=(im&&!["直线","组合框"].includes(c.kind))?`<img src="${imgUrl(im)}" style="position:absolute;inset:0;width:100%;height:100%;object-fit:fill" onerror="this.style.display='none'">`:"";
      // 组合框（2026-11-24 设计要求：以默认参数程序实例为准——无图，按 MCGS 组态无图样式渲染）：
      // 顶部白条（高=round(fontSize×4/3)+6≈25px，文本+▼）+ 下方灰底 brush + 虚线外框；
      // 用户另行指定显示栏图时图铺满白条（用户覆盖，非默认）。
      const comboBtnW=(c.kind==="组合框")?Math.min(24,Math.max(14,Math.round((c.rect?.[2]||100)*0.2))):0;
      const comboBarH=(c.kind==="组合框")?Math.round((c.fontSize||14)*4/3)+6:0;
      const comboHtml=(()=>{
        if(c.kind!=="组合框") return "";
        const images=c.comboImages||{};
        const btnW=comboBtnW,barH=comboBarH;
        const dropH=Math.max(0,(c.rect?.[3]||0)-barH);
        const rowH=Math.max(1,+c.rowHeight||35);
        let rows="";
        for(let y=0,i=0;y<dropH;y+=rowH,i++){
          const bg=i%2?c.evenBg:c.oddBg;
          rows+=`<div style="position:absolute;left:0;top:${y}px;width:100%;height:${Math.min(rowH,dropH-y)}px;background:${bg==null?"transparent":rgb(bg)};box-sizing:border-box;border-bottom:1px dotted #cbd3dc"></div>`;
        }
        const drop=`<div class="combo-drop-preview" style="position:absolute;left:0;top:${barH}px;width:100%;height:${dropH}px;overflow:hidden">${rows}${images.drop?`<img data-combo-canvas="drop" src="${imgUrl(images.drop)}" style="position:absolute;inset:0;width:100%;height:100%;object-fit:fill" onerror="this.style.display='none'">`:""}</div>`;
        const bar=`<div style="position:absolute;left:0;top:0;width:100%;height:${barH}px;background:#ffffff;border-bottom:1px solid #808080">${images.show?`<img data-combo-canvas="show" src="${imgUrl(images.show)}" style="position:absolute;inset:0;width:100%;height:100%;object-fit:fill" onerror="this.style.display='none'">`:""}</div>`;
        const arrow=`<div style="position:absolute;right:0;top:0;width:${btnW}px;height:${barH}px;background:transparent;display:flex;align-items:center;justify-content:center;color:#333;font-size:${Math.max(9,Math.round(barH*0.4))}px">▼</div>`;
        return drop+bar+arrow;
      })();
      // 百分比填充（2026-11-24 逆向 CDrawSliderFill）：方向由 rect 决定——宽>高=横向（左→右 50% 预览），
      // 高>宽=纵向（下→上 50% 预览）；填充色=fill。组态态无实时值，按 50% 示意填充。
      const pctHtml=(()=>{
        if(c.kind!=="百分比填充") return "";
        const [,,pw,ph]=c.rect||[0,0,100,60];
        const horiz=pw>=ph;
        const fc=c.fill===undefined?"#808080":(!isEmpty(c.fill)?rgb(c.fill):"transparent");
        const geo=horiz
          ? `left:0;top:0;width:50%;height:100%;`
          : `left:0;bottom:0;width:100%;height:50%;`;
        return `<div style="position:absolute;${geo}background:${fc}"></div>`;
      })();
      // 直线：rect 是 MCGS 逻辑参数（相对线段端点）——横线 h=0、竖线 w=0、斜线都非 0、宽高可负。
      // 线段 = (0,0)→(w,h) 相对端点；负宽高时起点偏置到容器内（容器见 ctlStyle 直线分支）。
      const svgLine=(()=>{
        if(c.kind!=="直线") return "";
        const [,,rw,rh]=c.rect||[0,0,100,0];
        const lw=Math.max(1,Math.min(30,+c.borderWidth||1));
        const lc=rgb(c.border)||rgb(c.color)||"#000000";
        const W=Math.max(Math.abs(rw),lw), H=Math.max(Math.abs(rh),lw);
        const nx=Math.min(0,rw), ny=Math.min(0,rh);
        let x1=-nx, y1=-ny, x2=x1+rw, y2=y1+rh;
        if(rh===0){ y1=y2=H/2; }             // 横线：垂直中线
        if(rw===0){ x1=x2=W/2; }             // 竖线：水平中线
        return `<svg style="position:absolute;inset:0;width:100%;height:100%;display:block;overflow:visible" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none"><line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="${lc}" stroke-width="${lw}" stroke-linecap="butt"/></svg>`;
      })();
      // 字体族（2026-11-24 设计要求：**字体暂时只支持宋体**）——所有带文本的构件一律宋体，
      // 不再看工程JSON fontFamily（老数据为 null 时也要显示宋体，避免与面板"宋体"不一致）。
      // 字体族走 CSS 类：inline style 里写字体名带的双引号会截断 style 属性，导致后面 color/对齐全失效。
      const fontCls=TEXT_KINDS.includes(c.kind)?"song":"";
      // 动画按钮文字对齐（2026-11-23 设计要求）：与原生一致，**相对整个控件**按对齐参数对齐；
      // 不再锁定右半区（旧实现 left:50%;width:50% 与原生行为不一致）。
      // 组合框（2026-11-23 设计要求截图定稿）：文本只在**顶部显示栏条**内（高=comboBarH），左对齐带内边距。
      // 文本垂直/水平居中（2026-11-27 v3）：MCGS 与浏览器统一按 rect 裁剪 + valign 居中绘制；
      // line-height 必须与 check_text.py 的 LINE_FACTOR=1.2 一致（旧 1.35 会把单行文字撑高、
      // 进而逼迫把构件高度放大到字高 2.3 倍，造成「框太大 + 同行错位」）。
      // align-items:${ai} 由工程JSON valign 决定，五类文本构件一律 =1（垂直居中）；
      // 同行构件的垂直中心由工程JSON布局统一，见设计规则 §3。
      const labelPos = c.kind==="组合框"
        ? `position:absolute;left:0;top:0;width:calc(100% - ${comboBtnW}px);height:${comboBarH}px;padding-left:4px;box-sizing:border-box;`
        : `position:relative;width:100%;height:100%;`;
      const labelJc = c.kind==="组合框" ? "flex-start" : jc;
      return `<div ${node} style="${st};justify-content:${jc};align-items:${ai};z-index:${z}">
        ${svgLine}${symbolPreview(c)}${comboHtml}${pctHtml}${imgHtml}
        <div class="label ${fontCls}" style="${labelPos}display:flex;overflow:hidden;justify-content:${labelJc};align-items:${ai};font-size:${Math.round((c.fontSize||14)*4/3)}px;line-height:1.2;font-weight:700;color:${color};text-align:${hAl===0?"left":hAl===2?"right":"center"}">${esc(text)}</div>
      </div>`;
    };
    canvas.innerHTML=list.map((control,index)=>renderControl(control,index)).join("");
    const available = new Set(editableControls().map(c => c.name));
    setSelection(selectedNames.filter(name => available.has(name)));
    paintSelection();
    canvas.onpointerdown = beginCanvasGesture;
  }
  // ---- 重叠构件（旧版逻辑）----
  // 几何：只有"大小接近且双方都被覆盖大半"才算重叠切换对象；大底图+小图标不算
  function overlaps(c){
    if(!c||!c.rect) return [];
    const win=project?.windows.find(w=>w.controls.some(x=>x.name===c.name)) || curWindowObj(); if(!win) return [];
    const a=c.rect, area=r=>Math.max(1,r[2]*r[3]);
    return controlsFor(win).filter(x=>{
      if(x.name===c.name||!x.rect) return false;
      const b=x.rect;
      const ix=Math.max(0,Math.min(a[0]+a[2],b[0]+b[2])-Math.max(a[0],b[0]));
      const iy=Math.max(0,Math.min(a[1]+a[3],b[1]+b[3])-Math.max(a[1],b[1]));
      const inter=ix*iy, ra=inter/area(a), rb=inter/area(b);
      const sizeRatio=Math.min(area(a),area(b))/Math.max(area(a),area(b));
      return ra>=0.6&&rb>=0.6&&sizeRatio>=0.5;
    }).sort((x,y)=>(y.z||0)-(x.z||0)).slice(0,12);
  }
  function isEditableControl(control) { return !!control && !control.locked && !control._pub && control.kind !== "外挂构件"; }
  function editableControls() { return (curWindowObj()?.controls || []).filter(isEditableControl); }
  function selectionUnit(name) {
    const group = (curWindowObj()?.editorGroups || []).find(members => members.includes(name));
    return group || [name];
  }
  function selectedEditorGroup() {
    const names = selectedNames;
    const unit = names.length ? selectionUnit(names[0]) : [];
    return unit.length > 1 && names.length === unit.length && names.every(name => unit.includes(name)) ? unit : null;
  }
  function selectionControls() {
    const byName = new Map(editableControls().map(control => [control.name, control]));
    return selectedNames.map(name => byName.get(name)).filter(Boolean);
  }
  function displaySelection() {
    if(selectedNames.length) selWin=curWin;
    paintSelection();
    renderTree();
    renderInspector();
  }
  function selectCtl(name, append=false) {
    if (!editableControls().some(control => control.name === name)) return;
    const unit = selectionUnit(name);
    setSelection(!append ? [name] : selectedNames.includes(name) ? selectedNames.filter(item => !unit.includes(item)) : [...selectedNames, name]);
    ctlState = 0;
    displaySelection();
  }
  const canvasSelectionHandles = [[0,0],[50,0],[100,0],[0,50],[100,50],[0,100],[50,100],[100,100]]
    .map(([left,top])=>`<i aria-hidden="true" style="left:${left}%;top:${top}%"></i>`).join("");
  function paintSelection() {
    const canvas = $("#canvas");
    $$("#canvas .canvas-decoration").forEach(el => el.remove());
    const names = new Set(selectedNames);
    const decoratedGroups = new Set();
    let anchorDecoration;
    for (const node of $$("#canvas .ctl")) {
      const own = node.dataset.pub !== "1";
      const isSelected = own && names.has(node.dataset.name);
      const unit = isSelected ? selectionUnit(node.dataset.name) : [];
      const group = unit.length > 1;
      node.classList.toggle("selected", isSelected);
      if (!showControlNames && !isSelected) continue;
      if (group && !showControlNames && decoratedGroups.has(unit)) continue;
      const decoration = document.createElement("div");
      const anchor=names.size>unit.length && unit.includes(selected);
      decoration.className=`canvas-decoration${isSelected && !group ? (anchor?" anchor":" member") : ""}`;
      decoration.dataset.name = own ? node.dataset.name : "";
      for (const field of ["left", "top", "width", "height"]) decoration.style[field] = node.style[field];
      if (showControlNames) {
        const label = document.createElement("span");
        label.textContent = node.dataset.displayName;
        decoration.append(label);
      }
      if (!group && isSelected) decoration.insertAdjacentHTML("beforeend",canvasSelectionHandles);
      if (!group && isSelected && anchor) anchorDecoration=decoration;
      else if (!group || showControlNames) canvas.append(decoration);
      if (group && !decoratedGroups.has(unit)) {
        decoratedGroups.add(unit);
        const relevant = curWindowObj().controls.filter(control => unit.includes(control.name));
        const [left,top,width,height] = controlBounds(relevant);
        const outline = document.createElement("div");
        outline.className = `canvas-decoration ${anchor ? "anchor" : "member"}`;
        outline.dataset.name = unit[0];
        Object.assign(outline.style, {left:`${left}px`,top:`${top}px`,width:`${width}px`,height:`${height}px`});
        outline.innerHTML = canvasSelectionHandles;
        if (anchor) anchorDecoration = outline;
        else canvas.append(outline);
      }
    }
    if(anchorDecoration) canvas.append(anchorDecoration);
  }
  function rectEdges(rect) {
    const [x,y,w,h] = rect;
    return [Math.min(x, x+w), Math.min(y, y+h), Math.max(x, x+w), Math.max(y, y+h)];
  }
  function controlBounds(controls) {
    const bounds = controls.map(control=>rectEdges(control.rect));
    const left = Math.min(...bounds.map(rect=>rect[0])), top = Math.min(...bounds.map(rect=>rect[1]));
    const right = Math.max(...bounds.map(rect=>rect[2])), bottom = Math.max(...bounds.map(rect=>rect[3]));
    return [left,top,right-left,bottom-top];
  }
  function geometryUnits(controls) {
    const byName = new Map(controls.map(control=>[control.name,control]));
    return controls.map(control=>{
      const names = selectionUnit(control.name);
      if (names.length===1) return control;
      if (names[0]!==control.name) return null;
      const members = names.map(name=>byName.get(name));
      return {name:control.name, rect:controlBounds(members), members, kind:"组合"};
    }).filter(Boolean);
  }
  function moveGeometryUnits(units, changes) {
    const byName = new Map(units.map(unit=>[unit.name,unit]));
    return changes.flatMap(([name, next])=>{
      const unit = byName.get(name);
      if (!unit.members) return [[name,next]];
      const previous = unit.rect;
      return unit.members.map(control=>{
        const rect = [...control.rect];
        for (const axis of [0,1]) {
          const shift = next[axis] - previous[axis];
          const oldSize = previous[axis+2], newSize = next[axis+2];
          if (!oldSize || oldSize===newSize) {
            rect[axis] += shift;
            continue;
          }
          const start = Math.round((rect[axis]-previous[axis])*newSize/oldSize);
          const end = Math.round((rect[axis]+rect[axis+2]-previous[axis])*newSize/oldSize);
          rect[axis] = next[axis]+start;
          rect[axis+2] = control.kind==="直线" ? end-start : Math.max(1,end-start);
        }
        return [control.name,rect];
      });
    });
  }
  function beginCanvasGesture(event) {
    if (event.button !== 0 || dragging) return;
    const canvas = event.currentTarget;
    const node = event.target.closest(".ctl");
    const hit = node && editableControls().find(c => node.dataset.pub !== "1" && c.name === node.dataset.name);
    event.preventDefault();
    if (node && !hit) return;
    if (hit && event.ctrlKey) { selectCtl(hit.name, true); return; }
    if (hit && !selectedNames.includes(hit.name)) selectCtl(hit.name);
    const windowName = curWin;
    const pointer = event.pointerId;
    const initial = selectionControls().map(control => ({name: control.name, rect:[...control.rect]}));
    const startNames = [...selectedNames];
    const origin = canvas.getBoundingClientRect();
    const canvasScale = zoom * uiScale;
    const sx = (event.clientX - origin.left) / canvasScale, sy = (event.clientY - origin.top) / canvasScale;
    const box = document.createElement("div");
    box.className = "canvas-marquee";
    const active = new Set(hit ? initial.map(c => c.name) : []);
    const moving = [...canvas.querySelectorAll(".ctl:not(.pub), .canvas-decoration")].filter(el => active.has(el.dataset.name));
    let moved = false, dx = 0, dy = 0;
    const move = e => {
      if (e.pointerId !== pointer) return;
      if (!moved && Math.hypot(e.clientX-event.clientX, e.clientY-event.clientY) < 3) return;
      moved = true;
      const bounds = canvas.getBoundingClientRect();
      dx = Math.round((e.clientX-bounds.left)/canvasScale - sx);
      dy = Math.round((e.clientY-bounds.top)/canvasScale - sy);
      if (hit) {
        for (const el of moving) el.style.translate = `${dx}px ${dy}px`;
      } else {
        if (!box.isConnected) canvas.append(box);
        const [left,top,right,bottom] = rectEdges([sx,sy,dx,dy]);
        Object.assign(box.style, {left:`${left}px`,top:`${top}px`,width:`${right-left}px`,height:`${bottom-top}px`});
      }
    };
    const end = e => {
      if (e.pointerId !== pointer) return;
      document.removeEventListener("pointermove", move);
      document.removeEventListener("pointerup", end);
      document.removeEventListener("pointercancel", end);
      box.remove();
      for (const el of moving) el.style.translate = "";
      dragging = null;
      if (e.type === "pointercancel" || windowName !== curWin) return;
      if (hit) {
        if (moved && (dx || dy)) applyGeometry(initial.map(({name,rect:[x,y,w,h]}) => [name,[x+dx,y+dy,w,h]]));
        else if (!moved) selectCtl(hit.name);
      } else {
        const [left,top,right,bottom] = rectEdges([sx,sy,dx,dy]);
        const names = moved ? editableControls().filter(control => {
          const [x,y,r,b] = rectEdges(control.rect);
          return x <= right && r >= left && y <= bottom && b >= top;
        }).map(c => c.name) : [];
        setSelection(event.ctrlKey && moved ? [...startNames, ...names] : names);
        displaySelection();
      }
    };
    dragging = {pointer};
    document.addEventListener("pointermove", move);
    document.addEventListener("pointerup", end);
    document.addEventListener("pointercancel", end);
  }

  function applyGeometry(changes, merge) {
    const operations = [];
    const current = new Map(editableControls().map(c => [c.name, c]));
    for (const [name, rect] of changes) {
      const control = current.get(name);
      if (!control || rect.every((value, index) => value === control.rect[index])) continue;
      control.rect = rect;
      operations.push({op:"set", window:curWin, control:name, path:"rect", value:rect});
    }
    if (!operations.length) return;
    commit({op:"batch", operations, merge}, !merge);
    renderCanvas();
    renderInspector();
  }

  function arrangeGeometry(controls, command) {
    const axis = ["top", "bottom", "center-y", "spread-y"].includes(command) ? 1 : 0;
    const edges = controls.map(control => rectEdges(control.rect));
    if (command.startsWith("spread-")) {
      const sorted = controls.map((control, index) => ({control, edges:edges[index]}))
        .sort((a,b) => a.edges[axis] - b.edges[axis]);
      const width = item => item.edges[axis+2] - item.edges[axis];
      const gap = (sorted.at(-1).edges[axis+2] - sorted[0].edges[axis] - sorted.reduce((sum,item) => sum + width(item), 0)) / (sorted.length-1);
      let next = sorted[0].edges[axis+2] + gap;
      return sorted.slice(1,-1).map(item => {
        const coords = [...item.control.rect];
        coords[axis] += Math.round(next - item.edges[axis]);
        next += width(item) + gap;
        return [item.control.name, coords];
      });
    }
    const anchor = edges.at(-1);
    if (command.startsWith("size-")) {
      const axes = command === "size-both" ? [0,1] : [command === "size-width" ? 0 : 1];
      return controls.slice(0,-1).map(control => {
        const rect = [...control.rect];
        const topLeft = rectEdges(rect);
        for (const i of axes) {
          const size = Math.max(control.kind === "直线" ? 0 : 1, anchor[i+2] - anchor[i]);
          rect[i+2] = rect[i+2] < 0 ? -size : size;
          rect[i] = topLeft[i] - Math.min(0, rect[i+2]);
        }
        return [control.name, rect];
      });
    }
    return controls.slice(0,-1).map((control,index) => {
      const coords = [...control.rect], r = edges[index];
      if (command === "center-both") {
        for (const i of [0,1]) coords[i] += Math.round((anchor[i]+anchor[i+2]-r[i]-r[i+2])/2);
      } else if (command.startsWith("center")) {
        coords[axis] += Math.round((anchor[axis]+anchor[axis+2]-r[axis]-r[axis+2])/2);
      } else {
        const edge = axis + (["right", "bottom"].includes(command) ? 2 : 0);
        coords[axis] += anchor[edge] - r[edge];
      }
      return [control.name, coords];
    });
  }

  function layerOrder(order, names, direction) {
    const chosen = new Set(names);
    if (direction === "front" || direction === "back") {
      const group = order.filter(name => chosen.has(name));
      const rest = order.filter(name => !chosen.has(name));
      return direction === "front" ? [...rest, ...group] : [...group, ...rest];
    }
    const result = [...order];
    const step = direction === "raise" ? 1 : -1;
    for (let i = step === 1 ? result.length-2 : 1; i >= 0 && i < result.length; i -= step) {
      if (chosen.has(result[i]) && !chosen.has(result[i+step])) {
        [result[i],result[i+step]] = [result[i+step],result[i]];
      }
    }
    return result;
  }

  function canvasCommand(action) {
    const controls = selectionControls();
    if (["front", "raise", "lower", "back"].includes(action)) {
      if (!controls.length) { toast("请先选择构件", true); return; }
      const window = curWindowObj(), order = window.controls.map(c => c.name);
      const next = layerOrder(order, selectedNames, action);
      if (next.every((name,index) => name === order[index])) return;
      const byName = new Map(window.controls.map(c => [c.name,c]));
      window.controls = next.map((name,z) => ({...byName.get(name),z}));
      commit({op:"reorder_controls",window:curWin,order:next},true);
      renderCanvas(); renderTree();
      return;
    }
    const minimum = action.startsWith("spread-") ? 3 : 2;
    const units = geometryUnits(controls);
    if (units.length < minimum) { toast(`此操作至少需要选中 ${minimum} 个构件或组合`, true); return; }
    applyGeometry(moveGeometryUnits(units, arrangeGeometry(units, action)));
  }

  function transformSymbols(action) {
    const controls=selectionControls();
    if(!controls.length || !controls.every(control=>isSymbol(control.kind))) {
      toast("请选择要调整方向的三角形或箭头",true);
      return;
    }
    const directions=SYMBOL_DIRECTIONS.map(([key])=>key);
    const operations=[];
    const set=(control,path,value)=>{
      if(control[path]===value) return;
      control[path]=value;
      operations.push({op:"set",window:curWin,control:control.name,path,value});
    };
    for(const control of controls) {
      const current=control.direction ?? (control.kind==="三角形"?"up":"right");
      const index=directions.indexOf(current);
      if(action.startsWith("rotate-")) {
        const step=action==="rotate-right"?1:3;
        set(control,"direction",directions[(index+step)%4]);
        continue;
      }
      const horizontal=action==="flip-horizontal";
      if((index%2===1)===horizontal) set(control,"direction",directions[(index+2)%4]);
      if(control.kind==="三角形") set(control,"tipPercent",100-(control.tipPercent??50));
    }
    if(!operations.length) return;
    commit({op:"batch",operations},true);
    renderCanvas(); renderInspector();
  }

  function copySelection(cut) {
    const names = new Set(selectionControls().map(c => c.name));
    if (!names.size) { toast("请先选择构件",true); return; }
    canvasClipboard = structuredClone(curWindowObj().controls.filter(c => names.has(c.name)));
    clipboardGroups = (curWindowObj().editorGroups || []).filter(group=>group.every(name=>names.has(name)));
    clipboardOffset = cut ? -1 : 0;
    if (cut) deleteControl();
    else toast(`已复制 ${canvasClipboard.length} 个构件`);
  }

  function pasteSelection() {
    const window = curWindowObj();
    if (!canvasClipboard.length || !window) { toast("没有可粘贴的构件",true); return; }
    const names = new Set(window.controls.map(c => c.name));
    const offset = ++clipboardOffset * 10;
    const renamed = new Map();
    const additions = canvasClipboard.map(original => {
      const control = structuredClone(original);
      const base = control.name;
      for (let copy = 1; names.has(control.name); copy++) control.name = `${base}_副本${copy === 1 ? "" : copy}`;
      renamed.set(base, control.name);
      names.add(control.name);
      delete control.id;
      delete control.locked;
      control.rect[0] += offset;
      control.rect[1] += offset;
      control.z = window.controls.length;
      window.controls.push(control);
      return control;
    });
    for (const control of additions) {
      if (control.unitLabel) {
        const label = renamed.get(control.unitLabel);
        if (label) control.unitLabel = label;
        else delete control.unitLabel;
      }
    }
    const groups = clipboardGroups.map(group=>group.map(name=>renamed.get(name)));
    if (groups.length) (window.editorGroups ||= []).push(...groups);
    setSelection(additions.map(c => c.name));
    const operations = additions.map(control_obj => ({op:"add_control",window:curWin,control_obj}));
    for (const members of groups) operations.push({op:"merge_editor_group",window:curWin,members});
    commit({op:"batch",operations},true);
    displaySelection(); renderCanvas();
  }

  function arrowGeometry(event) {
    const directions = {ArrowLeft:[0,-1,"left"],ArrowRight:[0,1,"right"],ArrowUp:[1,-1,"top"],ArrowDown:[1,1,"bottom"]};
    const [axis,delta,align] = directions[event.key];
    if (event.ctrlKey) { canvasCommand(align); return; }
    const units = geometryUnits(selectionControls());
    const changes = units.map(control => {
      const rect = [...control.rect];
      if (event.shiftKey) {
        const dimension = axis+2;
        const sign = Math.sign(rect[dimension]) || 1;
        rect[dimension] = sign * Math.max(control.kind === "直线" ? 0 : 1, Math.abs(rect[dimension]) + delta);
      } else rect[axis] += delta;
      return [control.name,rect];
    });
    applyGeometry(moveGeometryUnits(units, changes), JSON.stringify([curWin, selectedNames, event.shiftKey, event.key]));
  }

  // ---------- 属性面板 ----------
  function field(label,inner){ return `<div class="field"><label>${label}</label>${inner}</div>`; }
  // 常用色（工业 HMI 高频色）
  const PAL_COLORS=["#000000","#ffffff","#ff0000","#c00000","#ffa500","#ffff00","#00b050","#00703c","#0070c0","#1f3864","#7030a0","#00b0f0","#843c0c","#808080","#404040","#d9d9d9"];
  // 自定义色板：常用色点选立即生效并关闭；拾色器需确认后生效（取消还原）
  // 规则：字色（key 含 color）不可清空——文字必须有一色；填充/边线可清空，清空即「无填充/无边线」
  const EMPTY_SWATCH = "repeating-linear-gradient(45deg,#fff,#fff 4px,#ffd7d5 4px,#ffd7d5 8px)";
  function colorField(label,key,val){
    const isTextColor=/color/i.test(key);
    // 字色必须有一色：工程JSON为空时按默认黑显示（不允许出现"无"）
    const v=isEmpty(val)?(isTextColor?"#000000":""):hex(val);
    const clearable=!isTextColor;                              // 字色不给清空
    const emptyText=/fill/i.test(key)?"无填充":/border/i.test(key)?"无边线":"无";
    const swStyle=v?`background:${v}`:`background:${EMPTY_SWATCH}`;
    const grid=PAL_COLORS.map(c=>`<button type="button" class="pal-c" data-pal-c="${c}" style="background:${c}"></button>`).join("");
    return field(label,`<div class="color-row" data-ck="${key}">
      <button type="button" class="swatch-btn" data-swatch="${key}" style="${swStyle}" title="打开色板"></button>
      <input type="text" data-colortxt="${key}" value="${v}" placeholder="${emptyText}">
      ${clearable?`<button type="button" data-colorclr="${key}" title="清空（${emptyText}）">✕</button>`:""}
      <div class="pal-pop hidden" data-pop="${key}">
        <div class="pal-grid">${grid}</div>
        <div class="pal-row"><input type="color" class="pal-pick" data-pick="${key}" value="${v||'#ffffff'}"><span class="pal-hint">拾色器：选完点确认</span></div>
        <div class="pal-foot"><button type="button" class="pal-ok" data-ok="${key}">确认</button><button type="button" class="pal-cancel" data-cancel="${key}">取消</button></div>
      </div>
    </div>`);
  }
  function numField(label,key,val,step=1){ return field(label,`<input type="number" data-prop="${key}" value="${val??''}" step="${step}">`); }
  function textField(preview,key,val){
    const input=`<input id="inspector-text" type="text" data-prop="${key}" value="${esc(isEmpty(val)?"":val)}">`;
    return preview ? `<div class="field preview-content"><label for="inspector-text">预览文本</label>${input}</div>` : field("内容",input);
  }
  function selField(label,key,val,opts){ return field(label,`<select data-prop="${key}">${opts.map((o,i)=>`<option value="${i}" ${+val===i?"selected":""}>${o}</option>`).join("")}</select>`); }
  function actionHtml(text){
    const lines=String(text||"").split(/[；\n]+/).map(x=>x.trim()).filter(x=>x && !isEmpty(x));
    if(!lines.length) return "";
    return lines.map(line=>{ const m=line.match(/^([^：:]+)[：:]\s*(.*)$/); const label=m?m[1].trim():""; const val=m?m[2].trim():line;
      return `<div class="actrow"><span class="actlabel">${esc(label)}</span><span class="actval">${esc(val)}</span></div>`; }).join("");
  }
  function setInspTitle(kind, name){
    const el=$("#insp-title"); if(!el) return;
    el.innerHTML=`<span class="insp-kind">${esc(kind)}</span>${name?`<span class="insp-name">${esc(name)}</span>`:""}`;
  }
  function renderInspectorTabs(current, hasEvents=false){
    $$("#inspector .tab").forEach(button=>{
      if(button.dataset.tab==="events") button.hidden=!hasEvents;
      const active=button.dataset.tab===current;
      button.classList.toggle("active",active);
      button.setAttribute("aria-pressed",active);
    });
  }
  const groupMemberViews = new Map();
  async function changeEditorGroup(op) {
    const window = curWin;
    const members = [...selectedNames];
    if (await commit({op, window, members}, true) && window === curWin) displaySelection();
  }
  function selectedNativeGroup() {
    const control = selectedNames.length === 1 ? curCtl() : null;
    return control?.nativeChildren?.length && !control.locked ? control : null;
  }
  async function splitSelectedNativeGroup() {
    const group = selectedNativeGroup();
    if (!group) return;
    const window = curWin, control = group.name;
    const accepted = await confirmModal(`拆解「${control}」会按现有位置和顺序放置子件，增量导出时写入 MCP。确认拆解？`);
    if (!accepted || curWin!==window || selected!==control) return;
    const controls = curWindowObj().controls;
    const position = controls.findIndex(item=>item.name===control);
    const count = controls.length;
    if (!await commit({op:"split_native_group",window,control},true) || curWin!==window) return;
    const updated = curWindowObj().controls;
    setSelection(updated.slice(position,position+updated.length-count+1).map(item=>item.name));
    displaySelection();
  }
  function groupMemberGeometry(root, path) {
    let member = root;
    let rect = root.rect;
    let parent;
    for (const index of path) {
      parent = rect;
      member = member.nativeChildren[index];
      const [px,py,pw,ph] = parent;
      const [x,y,w,h] = member.rect;
      const left = Math.round(x*pw/10000), top = Math.round(y*ph/10000);
      rect = [px+left,py+top,Math.round((x+w)*pw/10000)-left,Math.round((y+h)*ph/10000)-top];
    }
    return {member, rect, parent};
  }
  function renderGroupMembers(body, controls, nativeOwner=null) {
    const window = curWin;
    const scroll = body.scrollTop;
    body.replaceChildren();
    let panelId = 0;
    const lookup = name => project?.windows.find(item=>item.name===window)?.controls.find(item=>item.name===name);
    function mount(container, control, owner, path) {
      const key = JSON.stringify([window, owner || control.name, path]);
      const view = groupMemberViews.get(key) || {page:"base", state:0, open:false};
      groupMemberViews.set(key, view);
      const details = document.createElement("details");
      details.className = "group-member";
      details.open = view.open;
      const label = control.kind==="type_5039" ? "图符" : control.kind==="type_503a" ? "合成单元" : control.kind;
      const role = {function:"功能构件",decoration:"装饰图元"}[control._nativeMemberRole];
      const caption = isUnsupportedControl(control) ? controlDisplayName(control) : `${label} · ${control.name}`;
      details.innerHTML = `<summary>${esc(caption)}${role ? ` <span class="badge">${role}</span>` : ""}</summary><div class="group-member-properties"></div>`;
      details.addEventListener("toggle", () => { view.open = details.open; });
      container.append(details);
      const root = details.lastElementChild;
      const suffix = `-member-${panelId++}`;
      const current = () => {
        if (!owner) return lookup(control.name);
        const group = lookup(owner);
        if (!group) return null;
        const {member, rect} = groupMemberGeometry(group,path);
        return {...member,rect};
      };
      const render = () => {
        const member = current();
        if (!member) return;
        if (member.nativeChildren) {
          root.replaceChildren();
          member.nativeChildren.forEach((child,index)=>mount(root,child,owner || member.name,[...path,index]));
          return;
        }
        if (member.kind.startsWith("type_") || member.kind==="外挂构件") {
          root.textContent = "此原生构件仅支持查看。";
          return;
        }
        if (owner && !groupMemberEdit) {
          root.textContent = "请保存并关闭工程，从开发入口重启后编辑此成员。";
          return;
        }
        const pages = [["base","基础"],["func","功能"]];
        if (member.kind==="动画按钮") pages.push(["events","事件"]);
        const buttons = pages.map(([id,label]) => `<button type="button" data-member-page="${id}" aria-pressed="${id===view.page}">${label}</button>`).join("");
        root.innerHTML = `<div class="group-member-tabs">${buttons}</div>` + renderControlProperties(member, view.page, view.state);
        root.querySelector(".del-group")?.remove();
        root.querySelectorAll("input[type=radio][name]").forEach(input => { input.name += suffix; });
        root.querySelectorAll("[id]").forEach(element=>{ element.id+=suffix; });
        root.querySelectorAll("label[for]").forEach(label=>{ label.htmlFor+=suffix; });
        const context = {root, window, current, render, getState:()=>view.state, setState:state=>{view.state=state;}};
        if (owner) {
          context.memberRequest = {control:owner, member_path:path};
          context.write = (field,value,immediate,receipt)=>{
            const group = lookup(owner);
            if (!group) return;
            if (field==="rect") {
              const {member,rect,parent} = groupMemberGeometry(group,path);
              value = value.map((size,i)=>size===rect[i] ? member.rect[i]
                : Math.round((size-(i<2 ? parent[i] : 0))*10000/parent[2+i%2]));
            }
            return setProp(window,owner,field,value,immediate,receipt,path);
          };
        }
        bindInspector(member, context);
        if (view.page==="func") bindFuncTab(member, context);
        root.querySelectorAll("[data-member-page]").forEach(button => button.onclick=()=>{
          view.page=button.dataset.memberPage;
          render();
        });
      };
      details.addEventListener("toggle", () => { if (details.open && !root.hasChildNodes()) render(); });
      if (details.open) render();
    }
    controls.forEach((control,index)=>mount(body,control,nativeOwner,nativeOwner ? [index] : []));
    body.scrollTop = scroll;
  }
  function renderControlProperties(c, page, editState=ctlState) {
    if(page==="base") return renderBase(c, editState)+renderStateTab(c);
    if(page==="events") return `<div class="group">${renderScriptField("mouseDownScript", "MouseDown(鼠标按下)", {value:c.mouseDownScript})}</div>`;
    return renderFuncTab(c);
  }
  function renderInspector(){
    const body=$("#inspector-body");
    const footer=$("#insp-footer");
    const tabsWrap=$("#inspector .tabs");
    const editorGroup=selectedEditorGroup();
    const nativeGroup=selectedNativeGroup();
    $("#btn-group").disabled=selectedNames.length<2 || !!editorGroup;
    $("#btn-ungroup").disabled=!(editorGroup || nativeGroup);
    $("#workspace-status").textContent=selectedNames.length ? `已选 ${selectedNames.length} 个构件` : inspectorWindowObj() ? "已选窗口" : "";
    const check=$("#btn-insp-vcheck");
    check.hidden=selectedNames.length>1;
    const moveDelToFooter=()=>{
      const dg=body.querySelector(".del-group");
      if(dg){ footer.innerHTML=dg.outerHTML; dg.remove(); footer.classList.remove("hidden"); }
      else { footer.innerHTML=""; footer.classList.add("hidden"); }
    };
    if (selectedNames.length > 1) {
      const group = editorGroup;
      setInspTitle(group ? "组合属性" : "构件属性", group ? `${group.length} 个构件` : `已选 ${selectedNames.length} 个 · 基准 ${selected}`);
      tabsWrap?.classList.add("hidden");
      if (group) renderGroupMembers(body, curWindowObj().controls.filter(control=>group.includes(control.name)));
      else body.innerHTML = '<div class="hint">可合并为组合，或批量调整构件。</div>';
      footer.innerHTML = `<button type="button" data-group-edit>${group ? "拆解组合" : "合并构件"}</button><button class="danger" type="button" data-group-delete>删除选中构件</button>`;
      footer.classList.remove("hidden");
      footer.querySelector("[data-group-edit]").onclick = () => changeEditorGroup(group ? "ungroup_editor_group" : "merge_editor_group");
      footer.querySelector("[data-group-delete]").onclick = deleteControl;
      return;
    }
    // 未选中构件 → 显示当前窗口属性（2026-11-21 设计要求：选中窗口时右侧是窗口属性）
    if(!selected){
      const w=inspectorWindowObj();
      setInspTitle("窗口属性", w ? w.name : "");
      // 窗口属性也走「基础/功能」两页（2026-11-21 设计要求：与构件一致）
      if(tabsWrap) tabsWrap.classList.remove("hidden");
      renderInspectorTabs(winTab);
      if(!w){ body.innerHTML = `<div class="hint">没有打开的窗口。</div>`; footer.innerHTML=""; footer.classList.add("hidden"); return; }
      body.innerHTML = (winTab==="func") ? renderWindowFunc(w) : renderWindowBase(w);
      bindWindowInspector();
      moveDelToFooter();
      return;
    }
    if(tabsWrap) tabsWrap.classList.remove("hidden");
    const c=curCtl(); if(!c){ return; }
    const hasEvents=c.kind==="动画按钮";
    if(tab==="events" && !hasEvents) tab="func";
    renderInspectorTabs(tab, hasEvents);
    const groupKind=c.kind==="type_5039"?"图符":c.kind==="type_503a"?"合成单元":"";
    setInspTitle("构件属性", isUnsupportedControl(c) ? controlDisplayName(c) : `${selected}（${groupKind || c.kind}）`);
    if(groupKind){
      tabsWrap?.classList.add("hidden");
      check.hidden=true;
      const children = c.nativeChildren || [];
      setInspTitle("组合属性", `${children.length} 个构件`);
      renderGroupMembers(body, children, c.name);
      if (!children.length) body.textContent = "此组合暂无可识别的成员属性。";
      footer.innerHTML = `<button type="button" data-split-native ${nativeGroup ? "" : "disabled"}>拆解组合</button><button type="button" class="danger" data-group-delete>删除选中构件</button>`;
      footer.classList.remove("hidden");
      footer.querySelector("[data-split-native]").onclick=()=>splitSelectedNativeGroup();
      footer.querySelector("[data-group-delete]").onclick=deleteControl;
      return;
    }
    if(c.kind==="外挂构件"){
      if(tabsWrap) tabsWrap.classList.add("hidden");
      check.hidden=true;
      body.textContent="此外挂构件随原 MCP 保留。";
      moveDelToFooter();
      return;
    }
    body.innerHTML=renderControlProperties(c, tab);
    if(tab==="base"){
      body.insertAdjacentHTML("afterbegin", `<div class="field"><label for="control-name">构件名称</label><input id="control-name" type="text" value="${esc(c.name)}" ${c.locked?"disabled":""}></div>`);
      const input=body.querySelector("#control-name");
      input.onkeydown=e=>{ if(e.key==="Enter" && !e.isComposing) input.blur(); };
      input.onchange=async()=>{
        const value=input.value.trim(), window=curWin, openId=openedProjectId;
        if(!value || value===c.name){ input.value=c.name; return; }
        if(curWindowObj().controls.some(item=>item.name===value)){
          input.value=c.name;
          toast("同一窗口内构件名称不能重复",true);
          return;
        }
        if(!await flushPatches() || openId!==openedProjectId) return;
        if(!await commit({op:"set",window,control:c.name,path:"name",value},true)){
          input.value=c.name;
          return;
        }
        if(openId!==openedProjectId || window!==curWin || (selected && selected!==c.name)) return;
        setSelection([value]);
        renderInspector(); renderCanvas(); renderTree(); renderState();
      };
    }
    bindInspector(c);
    if(tab==="func") bindFuncTab(c);
    moveDelToFooter();
    // 调试/验证：?pal=<key> 自动展开指定色板（fill/color/border）
    const palKey = new URLSearchParams(location.search).get("pal");
    if (palKey) {
      const pop = document.querySelector(`.pal-pop[data-pop="${palKey}"]`);
      if (pop) pop.classList.remove("hidden");
    }
  }
  // ---------- 窗口属性面板（2026-11-21 设计要求：未选构件 / 选中窗口时右侧显示） ----------
  // 字段与 MCGS 窗口属性页一一对应，native 索引见 offline-editor references/01 §6.2-6.5：
  //   窗口名→props[1]；宽/高→props[6]/[7]；定义子窗口→props[11]+[12]；
  //   子窗口模式→props[14]（0 非模态 / 1 模态 / 2 菜单）；背景色→props[15]；
  //   公共窗口引用→event_tail[-8:-4]（u32，0xFFFFFFFF=无）；启动窗口→WndControl/1。
  const WIN_MODES=["非模态","模态","菜单"];
  const WIN_BG_DEFAULT=[192,192,192];            // MCGS 原生窗口底色（不走构件的"空白=白"语义）
  function winColorRow(val){
    const v=isEmpty(val)?hex(WIN_BG_DEFAULT):hex(val);
    const grid=PAL_COLORS.map(c=>`<button type="button" class="pal-c" data-wpal-c="${c}" style="background:${c}"></button>`).join("");
    return `<div class="color-row" data-wck="bg">
      <button type="button" class="swatch-btn" data-wswatch="bg" style="background:${v}" title="打开色板"></button>
      <input type="text" data-wcolortxt="bg" value="${v}" placeholder="窗口底色">
      <div class="pal-pop hidden" data-wpop="bg">
        <div class="pal-grid">${grid}</div>
        <div class="pal-row"><input type="color" class="pal-pick" data-wpick="bg" value="${v}"><span class="pal-hint">拾色器：选完点确认</span></div>
        <div class="pal-foot"><button type="button" class="pal-ok" data-wok="bg">确认</button><button type="button" class="pal-cancel" data-wcancel="bg">取消</button></div>
      </div>
    </div>`;
  }
  // 窗口属性面板（2026-11-21 设计要求：分「基础/功能」两页，与构件一致）
  //   基础：窗口名称 → 背景颜色 → 子窗口和类型 → 窗口尺寸
  //   功能：启动脚本 / 循环脚本（含循环时间，先灰色待开放）/ 退出脚本
  function renderWindowBase(w){
    const size=w.size||((project.project||{}).resolution)||[800,480];
    const child=!!w.child, mode=+(w.childMode??1);
    const refW=w.refWindow || "";
    const others=orderedWindows().filter(x=>canReferenceWindow(w.name,x.name,project.windows));
    let h='';
    // ① 组一：窗口名称 + 背景颜色 + 公共窗口
    h+=`<div class="group"><div class="g-title">窗口</div>
      <div class="field"><label>窗口名称</label><input type="text" data-wprop="name" value="${esc(w.name)}" title="回车/失焦提交；其他窗口对它的引用会一起改"></div>
      <div class="field"><label>背景颜色</label><span class="wbg-inline">${winColorRow(w.bg)}</span></div>
      <div class="field"><label>公共窗口</label><select data-wprop="refWindow">
        <option value="">（不引用）</option>
        ${others.map(p=>`<option value="${esc(p.name)}" ${refW===p.name?"selected":""}>${esc(p.name)}</option>`).join("")}
      </select></div>
    </div>`;
    // ② 组二：子窗口勾选 + 类型 + 尺寸
    h+=`<div class="group"><div class="g-title">子窗口</div>
      <div class="vstack"><label class="radio"><input type="checkbox" data-wprop="child" ${child?"checked":""}>子窗口（弹出式，带标题栏）</label></div>`;
    if(child){
      h+=`<div class="field" style="margin-top:6px"><label>子窗口类型</label><select data-wprop="childMode">${WIN_MODES.map((m,i)=>`<option value="${i}" ${mode===i?"selected":""}>${m}</option>`).join("")}</select></div>
      <div class="row" style="margin-top:6px">
        <div class="field"><label>宽</label><input type="number" data-wprop="size.0" value="${size[0]??''}"></div>
        <div class="field"><label>高</label><input type="number" data-wprop="size.1" value="${size[1]??''}"></div>
      </div>`;
    } else {
      h+=`
      <div class="row" style="margin-top:6px">
        <div class="field"><label>宽</label><input type="number" value="${size[0]??''}" disabled title="只有子窗口才能设置窗口大小"></div>
        <div class="field"><label>高</label><input type="number" value="${size[1]??''}" disabled title="只有子窗口才能设置窗口大小"></div>
      </div>`;
    }
    h+=`</div>`;
    h+=`<div class="group del-group"><button type="button" class="del-ctl" data-wdel="1">🗑 删除窗口</button></div>`;
    return `<div class="win-insp">`+h+`</div>`;
  }
  function renderScriptField(key, label, {value="", placeholder="MCGS 脚本（为空=无）", windowScript=false}={}){
    const attrs=windowScript ? `data-wscript="${key}" rows="4" disabled` : `data-prop="${key}" rows="3"`;
    return `<div class="script-field"><label for="script-${key}">${esc(label)}</label>
      <textarea id="script-${key}" ${attrs} placeholder="${esc(placeholder)}">${esc(value || "")}</textarea></div>`;
  }
  function renderWindowFunc(w){
    const script=(key,label,placeholder)=>`<div class="group">
      ${renderScriptField(key, label, {placeholder, windowScript:true})}
      <div class="hint">待开放（脚本写入通道未接入）。</div></div>`;
    let h='';
    h+=script('start','启动脚本','窗口打开时执行的脚本，例：菜单状态=0');
    h+=`<div class="group">
      ${renderScriptField("loop", "循环脚本", {placeholder:"按循环时间周期性执行的脚本", windowScript:true})}
      <div class="field"><label>循环时间</label><input type="number" data-wloop="1" value="${w.loopMs??1000}" min="50" step="50" disabled title="待开放"></div>
      <div class="hint" style="margin-top:-2px">单位：毫秒（循环脚本的执行间隔）。</div>
      <div class="hint">待开放（循环脚本 + 循环时间写入通道未接入）。</div></div>`;
    h+=script('exit','退出脚本','窗口关闭时执行的脚本');
    return `<div class="win-insp">`+h+`</div>`;
  }
  function bindWindowInspector(){
    const w0=inspectorWindowObj(); if(!w0) return;
    const setW=(path,value)=>setProp(w0.name,null,path,value);
    document.querySelectorAll("[data-wprop]").forEach(el=>{
      const path=el.dataset.wprop;
      const handler=()=>{
        if(path==="name"){ renameWindow(w0.name, el.value.trim()); return; }
        if(path.startsWith("size.")){
          const i=+path.split(".")[1];
          const cur=[...((inspectorWindowObj()||{}).size||[800,480])];
          cur[i]=Math.max(1, Math.round(+el.value||1));
          setW("size",cur); renderCanvas();
          return;
        }
        if(path==="child"){
          setW("child",!!el.checked);
          renderInspector();              // 勾选后要显示子窗口模式
          return;
        }
        if(path==="childMode"){ setW("childMode",+el.value); return; }
        if(path==="refWindow"){ setW("refWindow", el.value||""); renderCanvas(); return; }
      };
      el.onchange=handler;
      if(el.tagName==="INPUT" && el.type==="number") el.oninput=handler;
    });
    // 背景色：复用构件色板的交互外观，独立绑定（不经过 bindInspector）
    const applyBg=(v)=>{
      let rgbv=null;
      if(Array.isArray(v)) rgbv=v.slice(0,3).map(Number);
      else if(typeof v==="number") rgbv=[(v>>16)&255,(v>>8)&255,v&255];
      else if(typeof v==="string"){
        const hx=hex(v);
        if(hx) rgbv=[parseInt(hx.slice(1,3),16),parseInt(hx.slice(3,5),16),parseInt(hx.slice(5,7),16)];
        else { const m=v.match(/\d{1,3}/g); if(m&&m.length>=3) rgbv=[+m[0],+m[1],+m[2]]; }
      }
      if(!rgbv) return;
      setW("bg",rgbv); renderCanvas();
      const hx=hex(rgbv), row=document.querySelector('.color-row[data-wck="bg"]');
      if(row){ const s=row.querySelector(".swatch-btn"); if(s) s.style.background=hx;
               const t=row.querySelector("[data-wcolortxt]"); if(t) t.value=hx; }
      const pk=document.querySelector('[data-wpick="bg"]'); if(pk) pk.value=hx;
    };
    const pop=()=>document.querySelector('[data-wpop="bg"]');
    const closePop=()=>{ const p=pop(); if(p) p.classList.add("hidden"); };
    const sw=document.querySelector('[data-wswatch="bg"]');
    if(sw) sw.onclick=(e)=>{ e.stopPropagation(); const p=pop(); if(p) p.classList.toggle("hidden"); };
    document.querySelectorAll("[data-wpal-c]").forEach(el=>el.onclick=()=>{
      applyBg(parseInt(el.dataset.wpalC.slice(1),16)); closePop();
    });
    const pick=document.querySelector('[data-wpick="bg"]');
    if(pick){
      pick.oninput=()=>{
        const hx=pick.value, row=document.querySelector('.color-row[data-wck="bg"]');
        if(row){ const s=row.querySelector(".swatch-btn"); if(s) s.style.background=hx;
                 const t=row.querySelector("[data-wcolortxt]"); if(t) t.value=hx; }
      };
    }
    const ok=document.querySelector('[data-wok="bg"]');
    if(ok) ok.onclick=()=>{ if(pick) applyBg(parseInt(pick.value.slice(1),16)); closePop(); };
    const cancel=document.querySelector('[data-wcancel="bg"]');
    if(cancel) cancel.onclick=closePop;
    const txt=document.querySelector('[data-wcolortxt="bg"]');
    if(txt) txt.onchange=()=>{ const v=parseHex(txt.value); if(v) applyBg(v); };
    const wst=document.querySelector("[data-wstart]");
    if(wst) wst.onclick=()=>setStartWindow(w0.name);
    const wdel=document.querySelector("[data-wdel]");
    if(wdel) wdel.onclick=()=>delWindow(w0.name);
  }
  // ---- 窗口改名 / 删除 / 启动窗口（右键菜单与窗口属性面板共用，单次点击即执行）----
  async function renameWindow(name,newName){
    const nn=String(newName||"").trim();
    if(!nn||nn===name) return;
    if((project.windows||[]).some(w=>w.name===nn)){ toast("窗口名已存在："+nn,true); return; }
    const r=await api("/api/patch",{op:"rename_window",window:name,new_name:nn,expect_revision:revision});
    if(!r.ok){ toast(r.error,true); return; }
    revision=r.revision;
    openTabs=openTabs.map(t=>t===name?nn:t);
    if(curWin===name) curWin=nn;
    selWin=nn;
    await refresh(true);
    toast("已改名："+nn);
  }
  async function delWindow(name){
    if(!confirm(`删除窗口「${name}」？\n\n窗口里的控件会一起删除；被其他窗口引用、或它是启动窗口时会被拒绝。`)) return;
    const r=await api("/api/patch",{op:"del_window",window:name,expect_revision:revision});
    if(!r.ok){ toast(r.error,true); return; }
    revision=r.revision;
    openTabs=openTabs.filter(t=>t!==name);
    if(curWin===name){ const rest=openTabs[0]||(project.windows.find(w=>w.name!==name)||{}).name||""; curWin=rest; }
    if(selWin===name) selWin=curWin||"";
    setSelection();
    await refresh(true);
    toast("已删除窗口："+name);
  }
  async function setStartWindow(name){
    const r=await api("/api/patch",{op:"set_start_window",name,expect_revision:revision});
    if(!r.ok){ toast(r.error,true); return; }
    revision=r.revision;
    await refresh(true);
    toast("启动窗口："+name);
  }
  // ---- 控件状态数与状态名（标准按钮 2 态 / 动画类按分段点）----
  function isBitDisplay(c){
    const mode = c.kind === "动画按钮" ? c.display_mode : c.bit_display;
    return ["bit", "位", "位显示", "1"].includes(String(mode));
  }
  function editSegmentValue(states, index, value){
    const next = states.map((state, i) => ({...state, value: state.value ?? i}));
    if (!next[index] || !Number.isFinite(Math.fround(value))) throw new Error("分段点须为有效浮点数");
    const edited = next[index];
    if (next.some(state => state !== edited && Math.fround(state.value) === Math.fround(value))) {
      throw new Error("分段点不能重复");
    }
    edited.value = value;
    next.sort((a,b) => a.value - b.value);
    return {states:next, index:next.indexOf(edited)};
  }
  function ctlStateCount(c){
    if(!c) return 0;
    if(c.kind==="标准按钮") return 2;
    if(["动画按钮","动画显示"].includes(c.kind) && (c.states||[]).length>1) return c.states.length;
    return 0;
  }
  function stateNames(c){
    if(c.kind==="标准按钮") return ["抬起","按下"];
    const arr=["动画按钮","动画显示"].includes(c.kind)?(c.states||[]):[];
    return arr.map((s,i)=>{ const t=isEmpty(s?.text)?"":String(s.text).trim(); return t?t.slice(0,6):`S${i}`; });
  }
  // 把某个叶子字段（text/color/fill）写进"当前状态"：标准按钮→up/down，动画类→states[i]
  function applyStateField(c,leaf,v,editState=ctlState,write=(path,value)=>setProp(curWin,c.name,path,value)){
    if(c.kind==="标准按钮"){
      // 相同属性勾选时两状态联动写入
      if(c.sameProps){
        ["up","down"].forEach(k=>{ const o={...(c[k]||{})}; o[leaf]=v; write(k,o); });
        return true;
      }
      const k=editState===0?"up":"down";
      const obj={...(c[k]||{})}; obj[leaf]=v;
      write(k,obj); return true;
    }
    if(["动画按钮","动画显示"].includes(c.kind) && (c.states||[]).length>1){
      const arr=JSON.parse(JSON.stringify(c.states));
      const i=Math.min(editState,arr.length-1);
      arr[i]={...(arr[i]||{})}; arr[i][leaf]=v;
      write("states",arr); return true;
    }
    return false;
  }

  function renderBase(c, editState=ctlState){
    const st=ctlStateOf(c, editState)||c;          // 面板状态视图（按控件级 ctlState 解析，不与窗口状态同步）
    const n=ctlStateCount(c);
    let h="";
    // ① 状态组：有状态的控件才显示，点击切换全局状态（画布/状态页/本面板联动）
    // ① 位置与尺寸（2026-11-22 设计要求：多状态构件此组放最上，其次才是状态）
    h+=`<div class="group geometry-card"><div class="g-title">位置与尺寸</div>
      <div class="geometry-fields">${numField("X","rect.0",c.rect?.[0])}${numField("Y","rect.1",c.rect?.[1])}
      ${numField("宽","rect.2",c.rect?.[2])}${numField("高","rect.3",c.rect?.[3])}</div>
    </div>`;
    if(n>0 && ["动画按钮","动画显示","标准按钮"].includes(c.kind)){
      // 分段状态（2026-11-22 设计要求截图定稿）：左侧 S{i} 点击切换当前状态；行内=文本内容只读（无文本灰色）+分段值+删除
      // 标准按钮：固定 S0 抬起 / S1 按下（无分段值、无增删）
      const isBtn = c.kind==="标准按钮";
      const bitMode = !isBtn && isBitDisplay(c);
      const names=stateNames(c);
      h+=`<div class="group"><div class="g-title">状态</div>`;
      h+=`<div class="seg-list">`;
      const segSrc = isBtn ? [{text:"抬起"},{text:"按下"}] : (c.states||[]);
      segSrc.forEach((st,i)=>{
        const val = st.value!==undefined && st.value!==null ? st.value : i;
        const stText = isEmpty(st.text) ? "" : String(st.text).trim();
        const nm = isBtn ? (i===0?"抬起":"按下") : (st.name||names[i]||`S${i}`);
        h+=`<div class="seg-row ${i===editState?"cur":""}">
          <span class="seg-sb ${i===editState?"active":""}" data-st-sel="${i}" title="点击切换到该状态">S${i}</span>
          ${isBtn?"":`<input type="number" data-st-value="${i}" step="any" value="${val}" title="分段点的值" style="flex:0 0 60px;min-width:0;height:28px;padding:3px 8px;border:1px solid #d0d7de;border-radius:6px;font-size:13px;text-align:center">`}
          <div class="seg-text ${stText?"":"empty"}" title="文本内容（只读）">${stText?esc(stText):'<span class="seg-none">无文本</span>'}</div>
          ${isBtn?"":`<button type="button" class="mini" data-st-del="${i}" ${names.length<=1 || bitMode && names.length<=2?"disabled":""} title="删除该分段点" style="flex:0 0 30px">−</button>`}
        </div>`;
      });
      if(!isBtn) h+=`<button type="button" class="mini" data-st-add="1" ${names.length>=50 || bitMode && names.length>=2?"disabled":""} style="align-self:flex-start">＋ 增加分段点</button>`;
      h+=`</div></div>`;
    } else if(n>0 && c.kind!=="标准按钮"){
      const names=stateNames(c);
      h+=`<div class="group"><div class="g-title">状态</div>
        <div class="statebar">${names.map((nm,i)=>`<button class="sb ${i===editState?"active":""}" data-cstate="${i}" title="S${i}${names[i]?" · "+names[i]:""}"><span class="si">S${i}</span><span class="sn">${esc(names[i]||"—")}</span></button>`).join("")}</div>
      </div>`;
    }
    // ② 状态选项（标准按钮）：与 MCGS 一致——勾选以 S0(抬起)为准把 S1(按下)同步成 S0，
    //    勾选后改任一态两态联动；两个默认都不勾，且导出写 same_attr 标志。
    if(c.kind==="标准按钮"){
      h+=`<div class="group"><div class="g-title">状态选项</div>
        <div class="row" style="gap:18px;margin-bottom:0">
          <label class="radio"><input type="checkbox" data-prop="sameProps" ${c.sameProps?"checked":""}>相同属性</label>
          <label class="radio"><input type="checkbox" data-prop="sameImage" ${c.sameImage?"checked":""}>相同图片</label>
        </div></div>`;
    }
    // ③④ 静态属性：按构件参数矩阵渲染（哪些构件有哪些参数，以 skill 文档/原生 MCGS 为准）
    // 标准按钮无线宽；动画按钮/动画显示无边线参数；位图/组合框无填充边线；输入框/百分比填充用边框类型
    const FIELD_MATRIX = {
      "标签":      {text:1,font:1,color:1,align:1,fill:1,border:1,lw:1},
      "输入框":    {text:1,font:1,color:1,align:1,fill:1,btype:1},
      "标准按钮":  {text:1,font:1,color:1,align:1,fill:1,border:1},
      "动画按钮":  {text:1,font:1,color:1,align:1,fill:1},
      "动画显示":  {text:1,font:1,color:1,align:1,fill:1},
      "矩形":      {fill:1,border:1,lw:1},
      "圆角矩形":  {fill:1,border:1,lw:1,radius:1},
      "椭圆":      {fill:1,border:1,lw:1},
      "直线":      {border:1,lw:1},
      "三角形":    {fill:1,border:1,lw:1},
      "箭头":      {fill:1,border:1,lw:1},
      "位图":      {},
      "组合框":    {},
      "百分比填充":{},   // 2026-11-24：字段走专属块（背景色/填充色/字符色/字号/边框类型）
    };
    const M = FIELD_MATRIX[c.kind] || {};
    const textKinds=["标签","标准按钮","输入框","动画显示","动画按钮"];
    if(Object.keys(M).length){
      h+=`<div class="group"><div class="g-title">基础属性${n>0?` <span class="st-tag">当前编辑 S${editState}</span>`:""}</div>`;
      if(M.text){
        const preview=c.kind==="输入框" || (c.kind==="标签" && outOf(c).on);
        h+=textField(preview,"text",st.text);
        if(preview) h+='<div class="hint" data-preview-hint hidden>请按变量用途填写字符串预览样值</div>';
      }
      if(M.font) h+=`<div class="row">
          <div class="field" style="flex:1 1 0"><label>字体</label><input type="text" value="宋体 加粗" disabled title="固定宋体加粗，暂不开放修改"></div>
          <div class="field" style="flex:0 0 92px"><label>字号</label><input type="number" data-prop="fontSize" value="${st.fontSize??c.fontSize??''}"></div>
        </div>`;
      if(M.color) h+=colorField("字色","color",st.color);
      if(M.align) h+=field("对齐", `<div class="row">
          <select data-prop="align">${H_ALIGN.map((o,i)=>`<option value="${i}" ${+((st.align??c.align??1))===i?"selected":""}>${o}</option>`).join("")}</select>
          <select data-prop="valign">${V_ALIGN.map((o,i)=>`<option value="${i}" ${+((st.valign??c.valign??1))===i?"selected":""}>${o}</option>`).join("")}</select>
        </div>`);
      if(M.fill) h+=colorField("填充","fill",st.fill);
      if(M.border) h+=colorField("边线","border",st.border??c.border);
      if(M.lw){
        const lwVal=Math.max(1,Math.min(6,+c.borderWidth||2));
        const lwItems=[1,2,3,4,5,6].map(nn=>`<div class="lw-item ${nn===lwVal?"cur":""}" data-lw="${nn}"><span class="lw-line" style="height:${nn}px"></span><span class="lw-n">${nn}</span></div>`).join("");
        h+=field("线宽", `<div class="lw-select" data-lwsel="1">
          <button type="button" class="lw-btn"><span class="lw-line" style="height:${lwVal}px"></span><span class="lw-n">${lwVal}</span><span class="lw-ar">▾</span></button>
          <div class="lw-pop hidden">${lwItems}</div>
        </div>`);
      }
      if(M.btype) h+=field("边框", `<select data-prop="borderType">${BT.map((o,i)=>`<option value="${i}" ${+(c.borderType??2)===i?"selected":""}>${o}</option>`).join("")}</select>`);
      if(M.radius) h+=numField("圆角","radius.0",c.radius?.[0]);
      if(isSymbol(c.kind)) h+=field("方向", `<select data-prop="direction">${SYMBOL_DIRECTIONS.map(([value,label])=>
        `<option value="${value}" ${(c.direction || (c.kind==="箭头"?"right":"up"))===value?"selected":""}>${label}</option>`).join("")}</select>`);
      if(c.kind==="三角形") h+=field("顶点位置 (%)", `<input type="number" data-prop="tipPercent" value="${c.tipPercent??50}" min="0" max="100" step="1">`);
      h+=`</div>`;
    }
    // 组合框基本属性（2026-11-23 设计要求：字体/字号/文本颜色/行高/奇行背景/偶行背景；
    // 字体统一宋体暂不开放；奇偶背景可清空=无填充；字号已打通（lfHeight=宋体串-28，样本控件4/5 实证）；
    // 背景图（显示栏/下拉框）数据层已通，UI 两图上传组件待做；「标题背景图」样本澄清不存在（仅两图）
    if(c.kind==="组合框"){
      h+=`<div class="group combo-props"><div class="g-title">基本属性</div>`;
      h+=`<div class="row" style="align-items:center">
          <div class="field" style="flex:1 1 0;grid-template-columns:auto minmax(0,1fr)"><label>字体</label><input type="text" value="宋体" disabled title="统一宋体，暂不开放修改"></div>
          <div class="field" style="flex:0 0 132px;grid-template-columns:auto 66px"><label>字号</label><input type="number" data-prop="fontSize" value="${c.fontSize??14}"></div>
        </div>`;
      h+=colorField("文本颜色","textColor",c.textColor);
      h+=numField("行高","rowHeight",c.rowHeight??35);
      h+=colorField("奇行背景","oddBg",c.oddBg);
      h+=colorField("偶行背景","evenBg",c.evenBg);
      // 两栏背景图（2026-11-23 设计要求：显示栏/下拉框，工程JSON comboImages={show,drop}）
      const ci=c.comboImages||{};
      h+=`<div class="group combo-props" style="margin-top:8px"><div class="g-title">背景图（显示栏 / 下拉框）</div>`;
      [["show","显示栏背景图"],["drop","下拉框背景图"]].forEach(([side,label])=>{
        const cur=ci[side]||"";
        h+=`<div class="field"><label>${label}</label><div class="row" style="gap:6px">
          <select data-cimg-pick="${side}" style="flex:1;min-width:0">
            <option value="">（从已有素材选择）</option>
            ${cur&&!ASSETS.includes(cur)?`<option value="${esc(cur)}" selected>⚠ 缺失：${esc(cur)}</option>`:""}
            ${ASSETS.map(f=>`<option value="${esc(f)}" ${f===cur?"selected":""}>${esc(f)}</option>`).join("")}
          </select>
          <button type="button" data-cimg-upload="${side}" title="选择本地图片">📁</button>
          <button type="button" data-cimg-clear="${side}" title="清除" ${cur?"":"disabled"}>✕</button>
        </div><div class="combo-image-preview" data-combo-preview="${side}" style="grid-column:1/-1;margin:6px 0 10px;min-height:64px;border:1px solid #d0d7de;border-radius:4px;background:repeating-conic-gradient(#edf0f4 0% 25%,#fff 0% 50%) 0 0/16px 16px;display:flex;align-items:center;justify-content:center;overflow:hidden">
          ${cur?`<img src="${imgUrl(cur)}" alt="${label}预览" style="display:block;max-width:100%;height:72px;object-fit:contain" onerror="this.alt='图片无法加载'">`:'<span style="color:#6b7785">未设置图片</span>'}
        </div>${cur?`<div class="hint">${esc(cur)}</div>`:""}</div>`;
      });
      h+=`</div>`;
      h+=`</div>`;
    }
    // 百分比填充基本属性（2026-11-24 逆向 CDrawSliderFill + 默认参数程序实测）：
    // 背景色/填充色/字符色/字号/边框类型；字体统一宋体；横纵向由 rect 决定（宽>高=横向），不设参数
    if(c.kind==="百分比填充"){
      h+=`<div class="group combo-props"><div class="g-title">基本属性</div>`;
      h+=`<div class="row" style="align-items:center">
          <div class="field" style="flex:1 1 0;grid-template-columns:auto minmax(0,1fr)"><label>字体</label><input type="text" value="宋体" disabled title="统一宋体，暂不开放修改"></div>
          <div class="field" style="flex:0 0 132px;grid-template-columns:auto 66px"><label>字号</label><input type="number" data-prop="fontSize" value="${c.fontSize??14}"></div>
        </div>`;
      h+=colorField("背景色","bg",c.bg);
      h+=colorField("填充色","fill",c.fill);
      h+=colorField("字符色","color",c.color);
      h+=field("边框类型", `<select data-prop="borderType">${[["0","（无边框）"],["1","普通边框"],["2","三维边框"]].map(([v,t])=>`<option value="${v}" ${+(c.borderType??2)===+v?"selected":""}>${t}</option>`).join("")}</select>`);
      h+=`<label class="radio" style="margin-bottom:6px"><input type="checkbox" data-prop="hidePercent" ${c.hidePercent?"checked":""}>不显示百分比填充信息</label>`;
      h+=`</div>`;
    }
    // 报警条基本属性（2026-11-24 设计要求）：填充色/边线色/字符色/字号；字体统一宋体
    if(c.kind==="报警条"){
      h+=`<div class="group combo-props"><div class="g-title">基本属性</div>`;
      h+=`<div class="row" style="align-items:center">
          <div class="field" style="flex:1 1 0;grid-template-columns:auto minmax(0,1fr)"><label>字体</label><input type="text" value="宋体" disabled title="统一宋体，暂不开放修改"></div>
          <div class="field" style="flex:0 0 132px;grid-template-columns:auto 66px"><label>字号</label><input type="number" data-prop="fontSize" value="${c.fontSize??14}"></div>
        </div>`;
      h+=`<div class="field"><label>报警对象</label><input type="text" data-prop="alarmObject" value="${esc(c.alarmObject||"")}" placeholder="变量/组对象名；留空显示所有报警"></div>`;
      h+=colorField("填充色","fill",c.fill);
      h+=colorField("边线色","border",c.border);
      h+=colorField("字符色","color",c.color);
      h+=`</div>`;
    }
    const HAS_IMAGE = new Set(["标签","位图","输入框","标准按钮","动画按钮","动画显示"]);   // ⑤ 图片（百分比填充/矩形等 MCGS 无图片属性）
    if(HAS_IMAGE.has(c.kind)) h+=renderImageGroup(c, editState);
    // 删除构件（写入文件走全档重建：快档不支持删除，保存时会自动降级）
    h+=`<div class="group del-group"><button type="button" class="del-ctl" data-del-ctl="1">🗑 删除构件</button></div>`;
    // 重叠构件（旧版逻辑）：大小接近且互相覆盖大半的构件，点选切换
    const ov=overlaps(c);
    if(ov.length){
      h+=`<div class="section-divider">重叠构件</div><div class="overlap">`;
      h+=ov.map(x=>`<div class="ov-item" data-pick="${esc(x.name)}"><span>${esc(x.name)}</span><span class="k">${esc(x.kind)}</span></div>`).join("");
      h+=`</div>`;
    }
    return h;
  }
  // 图片组：缩略图预览 + 素材下拉选择（写回当前状态；JSON 由后台处理，人工只选文件名）
  function shortPath(p){ if(!p) return ""; const parts=String(p).split(/[\\/]/).filter(Boolean); return parts.slice(-2).join("/"); }
  function renderImageGroup(c, editState=ctlState){
    const n=ctlStateCount(c);
    // 多状态构件（标准按钮抬起/按下、动画按钮/动画显示分段）统一（2026-11-22 设计要求）：
    // 全部状态图片卡片一起显示（一行两个），当前 ctlState 卡片高亮；点卡片只切参数编辑目标（不改画布）；
    // 素材下拉 / 本地上传 / 清除共用一套入口，写入当前高亮状态的图片（按构件类型落到正确字段）。
    if(n>0){
      const isBtn = c.kind==="标准按钮";
      // 各状态图源：标准按钮 S0=c.image / S1=c.down.image；动画类=states[i].image
      const imgOf = (i) => isBtn
        ? (i===0 ? imageList(c.image)[0] : imageList((c.down||{}).image)[0])||""
        : imageList((c.states||[])[i]?.image)[0]||"";
      const labelOf = (i) => isBtn ? (i===0?"抬起 S0":"按下 S1") : `S${i}`;
      const cards=Array.from({length:n},(_,i)=>{
        const main=imgOf(i);
        return `<div class="img-slot ${editState===i?"cur":""}" data-imgslot="${i}" title="点击编辑 ${labelOf(i)} 图片">
          <div class="is-label">${labelOf(i)}</div>
          <div class="is-thumb">${main?`<img src="${imgUrl(main)}" onerror="this.style.display='none'">`:'<span class="is-empty">无图片</span>'}</div>
        </div>`;
      }).join("");
      const curName=imgOf(Math.min(editState,n-1));
      const SRC_ORDER=[["user","项目 · 用户上传"],["ai","项目 · AI 切图"],["flat","项目 · 素材"],["system","系统图库"]];
      const srcOf=(f)=>{ const it=ASSET_ITEMS.find(x=>x.file===f); return it?it.source:"flat"; };
      const grouped=SRC_ORDER.map(([key,label])=>{
        const list=ASSETS.filter(f=>srcOf(f)===key).sort();
        if(!list.length) return "";
        return `<optgroup label="${label}">${list.map(f=>`<option value="${esc(f)}" ${f===curName?"selected":""}>${esc(f)}</option>`).join("")}</optgroup>`;
      }).join("");
      // 2026-11-22 设计要求：@sys 程序默认图**不在素材下拉显示**（用户不可选），
      // 也不能报「素材缺失」；图片仅支持选择、上传和清除。
      const _isSysDef = curName.startsWith("@sys:");
      const missingOpt=(curName && !_isSysDef && ASSETS.length && !ASSETS.includes(curName))
        ? `<option value="${esc(curName)}" selected>⚠ 缺失：${esc(curName)}</option>` : "";
      const gtitle = isBtn ? `图片（抬起 / 按下）` : `图片`;
      return `<div class="group"><div class="g-title">${gtitle} <span class="st-tag">编辑 ${labelOf(Math.min(editState,n-1))}</span></div>
        <div class="dual-img">${cards}</div>
        <div class="field"><label>素材</label>
          <select data-image-pick="1"><option value="">（从已有素材选择）</option>${missingOpt}${grouped}</select>
        </div>
        <div class="row" style="margin-bottom:6px"><button type="button" data-image-upload="1" style="flex:1">📁 选择本地图片…</button></div>
        ${curName && !_isSysDef && ASSETS.length && !ASSETS.includes(curName)
          ? `<div class="hint" style="color:#cf222e;margin-bottom:4px">⚠ 素材缺失：素材目录里没有「${esc(curName)}」</div>` : ""}
        <div class="row" style="margin-bottom:0;gap:6px">
          <button data-image-clear="1" style="flex:1">清除当前状态图片</button>
        </div>
      </div>`;
    }
    // 收集预览：当前状态的图（状态感知）或控件图
    const curImg=(()=>{ const st=stateOf(c)||c; return imageList(st.image); })();
    // 多状态控件：把全部状态图一起预览
    let preview=[...curImg];
    if(n>0){
      if(c.kind==="标准按钮"){ preview=[...imageList(c.up?.image),...imageList(c.down?.image)]; }
      else { (c.states||[]).forEach(s=>preview.push(...imageList(s.image))); }
    }
    const uniq=[...new Set(preview)].filter(x=>x);
    const curName=uniq[0]||"";
    // 按来源分组（select + optgroup，点击即展开，不能手输）
    const SRC_ORDER=[["user","项目 · 用户上传"],["ai","项目 · AI 切图"],["flat","项目 · 素材"],["system","系统图库"]];
    const srcOf=(f)=>{ const it=ASSET_ITEMS.find(x=>x.file===f); return it?it.source:"flat"; };
    const grouped=SRC_ORDER.map(([key,label])=>{
      const list=ASSETS.filter(f=>srcOf(f)===key).sort();
      if(!list.length) return "";
      return `<optgroup label="${label}">${list.map(f=>`<option value="${esc(f)}" ${f===curName?"selected":""}>${esc(f)}</option>`).join("")}</optgroup>`;
    }).join("");
    // 当前引用的图不在素材库（被删/改名）时，保留一个警示项
    // 只有素材列表确实加载完（非空）才判断缺失，否则加载期间会误报
    // 2026-11-22 设计要求：@sys 程序默认图不在素材下拉显示；默认图片只在新建时赋值
    const _isSysDef2 = curName.startsWith("@sys:");
    const missingOpt=(curName && !_isSysDef2 && ASSETS.length && !ASSETS.includes(curName))
      ? `<option value="${esc(curName)}" selected>⚠ 缺失：${esc(curName)}</option>` : "";
    const label=n>0?`图片 <span class="st-tag">编辑 S${editState}</span>`:"图片";
    return `<div class="group"><div class="g-title">${label}</div>
      ${uniq.length
        ? `<div class="img-preview">${uniq.map(x=>`<div class="img-thumb" title="${esc(x)}"><img src="${imgUrl(x)}" onerror="this.style.display='none'"><span class="img-name">${esc(x)}</span></div>`).join("")}</div>`
        : `<div class="img-preview"><div class="img-empty">无图片</div></div>`}
      <div class="field"><label>素材</label>
        <select data-image-pick="1">
          <option value="">（从已有素材选择）</option>
          ${missingOpt}${grouped}
        </select>
      </div>
      <div class="row" style="margin-bottom:6px">
        <button type="button" data-image-upload="1" style="flex:1">📁 选择本地图片…</button>
      </div>
      ${curName && !_isSysDef2 && ASSETS.length && !ASSETS.includes(curName)
        ? `<div class="hint" style="color:#cf222e;margin-bottom:4px">⚠ 素材缺失：素材目录里没有「${esc(curName)}」</div>` : ""}
      <div class="row" style="margin-bottom:0;gap:6px">
        <button data-image-clear="1" style="flex:1" ${c.kind==="位图"?'disabled title="位图必须有图片；需要透明占位时请选择透明PNG"':""}>清除当前${n>0?"状态":""}图片</button>
      </div>
    </div>`;
  }
  // ---------- 功能页：只列有写入文件通道的功能项（自有风格，不照搬 MCGS 四大组） ----------
  // 能力矩阵以 convert.py 的 _NK 白名单为准：click=按钮动作(CAniClick) visible=可见度(CAniVisible) input=输入绑定(binding)
  // 显示输出(edit 链路仅 create)/字符颜色动画(无通道)等不支持项一律不显示——不占位、不灰显。
  const FUNC_CAP = {
    "矩形":      { click: 1, visible: 1 },
    "圆角矩形":  { click: 1, visible: 1 },
    "椭圆":      { click: 1, visible: 1 },
    "直线":      { visible: 1 },
    "位图":      { click: 1, visible: 1 },
    "标签":      { click: 1, visible: 1, output: 1 },   // 标签：可挂按钮动作 + 显示输出（2026-11-20 设计要求）
    "组合框":    { comboSec: 1 },   // 2026-11-22 样本实证：条件+失效样式常驻，无使能表达式槽
    "标准按钮":  { click: 1, sec: 1 },   // 标准按钮：动作（开/关窗口、变量操作）+ 安全属性（2026-11-21 设计要求）
    "百分比填充":{ visible: 1 },   // 2026-11-22 设计要求：常驻可见度（同构通用 CAniVisible，已实证）
    "报警条":    { visible: 1 },   // 常驻可见度；与安全属性的不可见失效样式分开
    "输入框":    { input: 1, sec: 1 },   // 输入框：操作/安全属性（2026-11-23 设计要求：只有安全属性，无可见度）
    // 动画显示：变量显示 + 可见度（2026-11-23 设计要求：只有可见度，无安全属性）；
    // 动画按钮：变量显示/变量设置 + 安全属性
    "动画显示":  { bind: 1, visible: 1 },
    "动画按钮":  { bind: 1, abtn: 1, sec: 1 },
  };
  const CLICK_TYPES = [
    ["openWindow", "打开窗口"],
    ["closeWindow", "关闭窗口"],
    ["data", "数值操作"],
  ];
  // 数据对象值操作只有三种（2026-11-20 设计要求：按1松0/按0松1 不存在于图形类）
  const DATA_OPS = [["set1", "置1"], ["set0", "置0"], ["invert", "取反"]];
  // 动画按钮操作码（与 native control_patch 的 ABTN_BOOL_OPS/ABTN_VALUE_OPS 键名一致）
  const ABTN_BOOL_OPS = [["set1", "置1"], ["set0", "置0"], ["invert", "取反"],
    ["press1_release0", "按1松0"], ["press0_release1", "按0松1"]];
  const ABTN_VALUE_OPS = [["switch_segment", "切换分段点"], ["set_const", "设置常量"],
    ["add", "加"], ["sub", "减"], ["inc", "递加"], ["dec", "递减"],
    ["cycle_add", "循环加"], ["cycle_sub", "循环减"], ["period_add", "周期加"], ["period_sub", "周期减"]];
  const ABTN_CATS = [["bool", "布尔操作"], ["bit", "位操作"], ["value", "数值操作"]];
  // 参数联动矩阵（2026-11-23 设计要求，对照 MCGS 原生）：键=操作，值=显示的参数字段；
  // 布尔操作/切换分段点=无参数。迟滞时间/执行间隔单位=×0.1秒。
  const ABTN_PARAM_FIELDS = {
    set_const:   ["operand"],
    add:         ["operand", "upper"],
    sub:         ["operand", "lower"],
    inc:         ["operand", "upper", "delay", "interval"],
    dec:         ["operand", "lower", "delay", "interval"],
    cycle_add:   ["operand", "upper", "lower", "delay", "interval"],
    cycle_sub:   ["operand", "upper", "lower", "delay", "interval"],
    period_add:  ["operand", "upper", "lower", "delay", "interval"],
    period_sub:  ["operand", "upper", "lower", "delay", "interval"],
  };
  const KNOWN_ACTS = CLICK_TYPES.map(([t]) => t);          // 浏览器可编辑的动作类型
  // UI 未开放编辑的动作（如 退出系统/运行策略/打印窗口）必须原样保留，禁止隐式删除（B 线边界：不动"它做什么"）
  function otherActs(c) {
    return actsOf(c).filter(a => a && !KNOWN_ACTS.some(t => actMatches(a, t)));
  }

  function funcCap(c) { return FUNC_CAP[c.kind] || {}; }
  function actsOf(c) { return Array.isArray(c.actions) ? c.actions : []; }
  // v2 工程JSON动作有两种写法：新 UI 用 {type:"data"}，工程JSON/导出用 {action:"set1"}。
  // 必须两种都认，否则图形类动作行会误判为「未勾选」→ 置灰且写不回（2026-11-22 修复）。
  const DATA_ACTIONS = ["set1", "set0", "invert", "press_release_1_0", "press_release_0_1"];
  function actMatches(a, type) {
    if (!a || typeof a !== "object") return false;
    if (a.type === type) return true;
    if (type === "data") return DATA_ACTIONS.includes(a.action);
    if (type === "openWindow") return a.action === "openWindow";
    if (type === "closeWindow") return a.action === "closeWindow";
    return false;
  }
  function actOf(c, type) { return actsOf(c).find(a => actMatches(a, type)) || null; }

  function bindFuncTab(c, context=controlInspectorContext()) {
    const {root, window, current, render} = context;
    const $ = selector => root.querySelector(selector);
    const $$ = selector => Array.from(root.querySelectorAll(selector));
    const write = context.write || ((path, value, immediate, receipt) => setProp(window, c.name, path, value, immediate, receipt));

    const setA = (arr) => write("actions", arr);
    // 读-改-写必须现查最新控件对象（commit 回拉整树替换 project 后闭包 c 会孤儿化，见 bindInspector 注释）
    const cloneActs = () => { const cur = current() || c; return JSON.parse(JSON.stringify(actsOf(cur))); };

    // 主勾选：按钮动作 = 启用/停用整组（不自动勾任何单项！）
    // 工程JSON语义：actions=null 未启用；actions=[] 启用但未勾任何单项；数组非空=启用的动作集
    $$("[data-func]").forEach(el => el.onchange = () => {
      const k = el.dataset.func;
      if (k === "click") {
        setA(el.checked ? [] : null);
      } else if (k === "visible") {
        // 勾选时带入当前 radio 选中的 mode（mode 常态可选，未勾选时选择不写工程JSON）
        const curMode = +(($('input[data-prop="visibility.mode"]:checked') || {}).value || 0);
        write("visibility", el.checked ? { expression: "", mode: curMode } : null);
      } else if (k === "output") {
        write("showOutput", !!el.checked);
        if(el.checked) ensureLabelNumericDefaults(current() || c, write);
        if (el.checked && !(current() || c).displayVar) write("displayVar", "");
      } else if (k === "input") {
        write("inputVar", el.checked ? "" : null);
      } else if (k === "textColorAnim") {
        write("textColorAnim", !!el.checked);
      } else if (k === "bind") {
        // 变量显示主开关：关→清变量与显示模式字段；开→绑定空串待选
        // 2026-11-23 修：原清理列表只有动画显示字段（bit_display/bit），动画按钮的
        // display_mode/display_bit 残留不清。
        const cur = current() || c;
        if (el.checked) {
          if (cur.binding == null) write("binding", "");
        } else {
          const clr = cur.kind === "动画按钮"
            ? ["binding", "display_mode", "display_bit"]
            : ["binding", "bit_display", "bit"];
          clr.forEach(p => { if (cur[p] != null) write(p, null); });
        }
      } else if (k === "abtn") {
        // 变量设置主开关：关→清 output_binding 及其参数；开→写全默认（类别=布尔、操作=置1，
        // 2026-11-23 设计要求：默认选择置1不留空，布尔操作不显示操作数/上下限）
        const cur = current() || c;
        if (el.checked) {
          if (cur.output_binding == null) write("output_binding", "");
          write("output_category", "bool");
          write("op", "set1");
        } else {
          ["output_binding", "output_category", "output_bit", "same_variable", "op",
           "operand", "upper", "lower", "delay", "interval"].forEach(p => {
            if (cur[p] != null) write(p, null);
          });
        }
      }
      render();
    });

    // 单个动作勾选（打开窗口 / 关闭窗口 / 数据对象值操作）
    $$("[data-func-act]").forEach(el => el.onchange = () => {
      const type = el.dataset.funcAct;
      const arr = cloneActs();
      const i = arr.findIndex(a => actMatches(a, type));
      if (el.checked) {
        // 新建动作统一用工程JSON格式 {action, target}（converter 只认这个，2026-11-22）
        if (i < 0) arr.push(type === "data"
          ? { action: "set1", target: "", bit: null, constant: null }
          : { action: type, target: "" });
      } else if (i >= 0) {
        arr.splice(i, 1);
      }
      setA(arr);
      render();
    });

    // 动作参数（窗口 / 操作 / 变量）——读写统一用工程JSON字段 action/target（2026-11-22）
    $$("[data-func-arg]").forEach(el => { const handler = () => {
      const [type, field] = el.dataset.funcArg.split(".");
      const arr = cloneActs();
      const a = arr.find(x => actMatches(x, type));
      if (!a) return;
      if (field === "window") {
        a.target = el.value;
        delete a.target_id;
        delete a.window_id; // actual native IDs are resolved by the exporter from the target name
      } else if (field === "op") {
        a.action = el.value;
      } else if (field === "var") {
        const raw = el.value.trim();
        if(!checkBoundVariable(el,raw,numericVariables))return;
        a.target = raw;
        const v = (project.variables || []).find(x => x.name === raw);
        a.target_id = v?.id ?? null;
      }
      setA(arr);
    };
      el.onchange = handler;
    });

    // 动画类专用：数值/枚举字段类型化 + 联动重渲染（data-prop 通用 handler 对 select 默认存字符串）
    $$("[data-aprop]").forEach(el => {
      el.onchange = () => {
        const p = el.dataset.aprop;
        // 2026-11-23 修：operand/upper/lower 也类型化（原只转 delay/interval，工程JSON存成字符串）
        const num = ["bit", "display_bit", "output_bit", "delay", "interval",
                     "operand", "upper", "lower"].includes(p);
        let v = el.type === "checkbox" ? el.checked : el.value;
        if (num) v = v === "" || v == null ? null : +v;
        if (["bit", "display_bit", "output_bit"].includes(p) &&
            (!Number.isInteger(v) || v < 0 || v > 31)) {
          toast("位号须为 0–31 的整数", true); render(); return;
        }
        if (["display_mode", "bit_display"].includes(p) && v === "bit" &&
            (current()?.states?.length ?? 2) !== 2) {
          toast("位显示需要恰好两个状态，请先调整分段数量", true); render(); return;
        }
        // 动画类变量字段（2026-11-22 设计要求）：只能变量名，整数/浮点；位显示必须整数。
        if (["binding", "output_binding"].includes(p) && el.tagName === "INPUT") {
          v=v.trim();
          if(!checkBoundVariable(el,v,bindingTypes(current()||{},p)))return;
        }
        if (["display_mode", "bit_display"].includes(p) && v === "bit") {
          const bound = project.variables.find(variable => variable.name === current()?.binding);
          if (bound && varKindOf(bound) !== 1) {
            toast("位显示只使用整数变量", true); render(); return;
          }
        }
        if((p==="output_category"&&v==="bit")||(p==="same_variable"&&v&&current()?.output_category==="bit")){
          const control=current();
          const target=p==="same_variable"||control?.same_variable?control?.binding:control?.output_binding;
          const bound=project.variables.find(variable=>variable.name===target);
          if(bound&&varKindOf(bound)!==1){toast("位操作需要整数变量",true);render();return;}
        }
        write(p, v);
        if((p==="same_variable"&&v)||(p==="binding"&&current()?.same_variable)) write("output_binding", current()?.binding||"");
        // 2026-11-23 设计要求：类别切换后操作必须跟着换类别——布尔/位用布尔操作集（默认置1）、
        // 数值用数值操作集（默认切换分段点），旧 op 残留会让 native 校验报错。
        if (p === "output_category") {
          const cur1 = current() || {};
          const table = v === "value" ? ABTN_VALUE_OPS : ABTN_BOOL_OPS;
          if (!table.some(([opv]) => opv === cur1.op)) {
            write("op", table[0][0]);
          }
        }
        // 显示模式/类别/同变量开关改变后，条件区（位号/op 选项/设置变量）需重建；
        // 2026-11-23 修：binding/output_binding 也要重建——否则填完变量主开关不勾上、
        // 其余字段不启用（onchange 在失焦时触发，重建不丢输入焦点）。
        if (["bit_display", "display_mode", "output_category", "same_variable", "op",
             "binding", "output_binding"].includes(p)) render();
      };
    });
  }

  // ---- v2 功能字段取值（兼容旧扁平写法）----
  function floatFormatFields(c,on,disAttr){
    const natural=c.naturalDecimal??true;
    let h="";
    h+=`<label class="radio"><input type="checkbox" data-prop="naturalDecimal" ${natural?"checked":""} ${disAttr(on)}>自然小数</label>`;
    if(natural){
      h+=`<div class="row" style="gap:6px;align-items:center"><span class="mini-lab">最大有效位数</span><input type="number" data-prop="maxSignificantDigits" value="${c.maxSignificantDigits??0}" min="0" max="16" step="1" ${disAttr(on)} title="0 为自动，1–16 为指定的有效位数" style="flex:0 0 76px"></div>`;
    }else{
      h+=`<div class="row" style="gap:6px;align-items:center"><span class="mini-lab">最小整数位数</span><input type="number" data-prop="minIntegerDigits" value="${c.minIntegerDigits??1}" min="1" max="16" step="1" ${disAttr(on)} style="flex:0 0 76px"></div>`;
    }
    h+=`<div class="row" style="gap:6px;align-items:center"><span class="mini-lab">固定小数位数</span><input type="number" data-prop="decimals" value="${natural?-1:(c.decimals??2)}" min="${natural?-1:0}" max="6" step="1" ${disAttr(on&&!natural)} style="flex:0 0 76px"></div>`;
    h+=`<label class="radio"><input type="checkbox" data-prop="roundHalf" ${(!natural&&(c.roundHalf??true))?"checked":""} ${disAttr(on&&!natural)}>四舍五入</label>`;
    return h;
  }
  function ensureLabelNumericDefaults(c, write=(key,value)=>setProp(curWin,c.name,key,value)){
    if(!c || c.kind!=="标签") return;
    const defaults={numberFormat:3,naturalDecimal:true,minIntegerDigits:1,maxSignificantDigits:0,decimals:2};
    for(const [key,value] of Object.entries(defaults)){
      if(c[key]==null) write(key,value);
    }
  }
  const outOf = (c) => {
    const o = (c && c.output) || null;
    if (o && typeof o === "object") {
      return { on: !!o.enabled, var: o.var || "", type: o.type || "number",
               bit: o.bit, expr: o.expression || "", offText: o.offText || "", onText: o.onText || "" };
    }
    return { on: !!(c && (c.showOutput || c.displayVar)), var: (c && c.displayVar) || "",
             type: (c && c.outputType) || "number", bit: (c && c.outputBit),
             expr: (c && c.expression) || "", offText: (c && c.offText) || "", onText: (c && c.onText) || "" };
  };
  const visOf = (c) => {
    const v = (c && c.visible) || (c && c.visibility) || null;
    if (v && typeof v === "object") return { on: v.enabled !== false, expr: v.expression || "" };
    if (typeof v === "string") return { on: !!v, expr: v };
    return { on: false, expr: "" };
  };

  // 动画类功能块（2026-11-22 设计要求）：
  //   动画显示=变量显示；动画按钮=变量显示 + 变量设置 + 安全属性。
  //   可见度由通用 ④可见度 块（cap.visible）渲染，动画显示已登记。
  //   字段键名与 native control_patch 一致：binding/bit_display/bit（显示）、
  //   display_mode/display_bit、output_binding/output_category/output_bit/same_variable/op/...（设置）。
  function renderAnimFunc(c) {
    let h = "";
    const isBtn = c.kind === "动画按钮";
    // 动画显示（2026-11-22 设计要求）：变量显示常驻无勾选，直接填变量，数值/位显示二选一。
    // 动画按钮：仍为勾选式（bind 主开关）。
    const alwaysBind = c.kind === "动画显示";
    // 2026-11-23 修：主开关语义 = 字段为 null 未启用、"" 启用待填（与 bind/abtn handler 写入一致）。
    // 原判断把 "" 当未启用 → 勾选主开关立刻弹回、参数区一直禁用。
    const bindOn = alwaysBind || (c.binding !== undefined && c.binding !== null);
    const dis = (on) => on ? "" : "disabled";

    // —— 变量显示 ——
    // 2026-11-22 设计要求：显示方式在前、变量在后；变量与表达式都用输入框（可填变量或表达式）。
    h += `<div class="group"><div class="g-title">变量显示 ${alwaysBind ? "" :
      `<label class="func-item"><input type="checkbox" ${bindOn ? "checked" : ""} data-func="bind"></label>`}</div>`;
    // 显示方式 + 位号（放前面）
    if (isBtn) {
      // 动画按钮：显示模式（数值/位显示） + 位号
      const dm = (c.display_mode === "bit" || c.display_mode === "位" || c.display_mode === 1) ? "bit" : "value";
      h += `<div class="field wide ${bindOn ? "" : "dis"}"><label>显示模式</label><div class="row"><select data-aprop="display_mode" ${dis(bindOn)}>` +
        `<option value="value" ${dm === "value" ? "selected" : ""}>数值显示</option>` +
        `<option value="bit" ${dm === "bit" ? "selected" : ""}>位显示</option></select></div></div>`;
      if (dm === "bit") {
        h += `<div class="field wide ${bindOn ? "" : "dis"}"><label>显示位号</label><div class="row">` +
          `<input type="number" data-aprop="display_bit" value="${c.display_bit ?? 0}" min="0" max="31" ${dis(bindOn)} style="flex:0 0 90px"></div></div>`;
      }
    } else {
      // 动画显示：位显示开关 + 位号
      const bd = ["bit", "位", "位显示", "1"].includes(String(c.bit_display));
      h += `<div class="field wide"><label>显示方式</label><div class="row"><select data-aprop="bit_display">` +
        `<option value="value" ${bd ? "" : "selected"}>数值显示</option>` +
        `<option value="bit" ${bd ? "selected" : ""}>位显示</option></select></div></div>`;
      if (bd) {
        h += `<div class="field wide"><label>位号</label><div class="row">` +
          `<input type="number" data-aprop="bit" value="${c.bit ?? 0}" min="0" max="31" style="flex:0 0 90px"></div></div>`;
      }
    }
    // 变量（2026-11-22 设计要求：只能填变量名，不能表达式/常量）
    // 2026-11-23 修：未启用时与显示模式一致加 disabled（原来只有 CSS 灰化，仍可输入，语义混乱）
    h += `<div class="field wide ${alwaysBind ? "" : (bindOn ? "" : "dis")}"><label>变量</label><div class="row">` +
      `<input type="text" data-aprop="binding" value="${esc(c.binding || "")}" ${alwaysBind ? "" : dis(bindOn)} placeholder="变量名" style="flex:1;min-width:0">` +
      `</div></div>`;
    h += `</div>`;

    if (isBtn) {
      // —— 变量设置（动画按钮独有）——
      // 2026-11-23 修：outOn 同 bindOn，null=未启用、""=启用待填（"" 原被当未启用→勾选弹回）
      const outOn = c.output_binding !== undefined && c.output_binding !== null;
      h += `<div class="group"><div class="g-title">变量设置 <label class="func-item"><input type="checkbox" ${outOn ? "checked" : ""} data-func="abtn"></label></div>`;
      // 同变量开关（2026-11-23 设计要求，反转）：**勾选**=设置变量与显示变量不同，可单独填设置变量；
      // 不勾=设置操作直接作用于显示变量（隐藏设置变量输入）。原实现勾选隐藏、不勾显示，做反了。
      h += `<label class="radio" style="margin-bottom:8px"><input type="checkbox" data-aprop="same_variable" ${c.same_variable ? "checked" : ""} ${dis(outOn)}>设置变量与显示变量相同</label>`;
      if (!c.same_variable) {
        h += `<div class="field wide ${outOn ? "" : "dis"}"><label>设置变量</label><div class="row">` +
          `<input type="text" data-aprop="output_binding" value="${esc(c.output_binding || "")}" ${dis(outOn)} placeholder="变量名" style="flex:1;min-width:0"></div></div>`;
      }
      const cat = ABTN_CATS.some(([v]) => v === c.output_category) ? c.output_category : "bool";
      h += `<div class="field wide ${outOn ? "" : "dis"}"><label>操作类别</label><div class="row"><select data-aprop="output_category" ${dis(outOn)}>` +
        ABTN_CATS.map(([v, t]) => `<option value="${v}" ${cat === v ? "selected" : ""}>${t}</option>`).join("") +
        `</select></div></div>`;
      if (cat === "bit") {
        h += `<div class="field wide ${outOn ? "" : "dis"}"><label>设置位号</label><div class="row">` +
          `<input type="number" data-aprop="output_bit" value="${c.output_bit ?? 0}" min="0" max="31" ${dis(outOn)} style="flex:0 0 90px"></div></div>`;
      }
      const ops = cat === "value" ? ABTN_VALUE_OPS : ABTN_BOOL_OPS;
      // 2026-11-23 设计要求：操作默认按类别取第一项（布尔=置1），不留空；
      // 非法残留 op（跨类别切换遗留）不再渲染成额外 option，直接显示类别默认。
      const opOk = ops.some(([v]) => v === c.op);
      const curOp = opOk ? c.op : ops[0][0];
      h += `<div class="field wide ${outOn ? "" : "dis"}"><label>操作</label><div class="row"><select data-aprop="op" ${dis(outOn)}>` +
        ops.map(([v, t]) => `<option value="${v}" ${curOp === v ? "selected" : ""}>${t}</option>`).join("") +
        `</select></div></div>`;
      // 参数按操作联动（2026-11-23 设计要求，对照 MCGS 原生）：
      //   布尔操作/切换分段点=无参数；设置常量=操作数；加=操作数+上限；减=操作数+下限；
      //   递加=操作数+上限+迟滞+间隔；递减=操作数+下限+迟滞+间隔；
      //   循环加/减、周期加/减=操作数+上限+下限+迟滞+间隔。迟滞/执行间隔单位=×0.1秒。
      const pf = ABTN_PARAM_FIELDS[curOp] || [];
      const pfHas = (k) => pf.includes(k);
      const numRow = (lbl, key, def, extra) => pfHas(key)
        ? `<div class="field wide ${outOn ? "" : "dis"}"><label>${lbl}</label><div class="row">` +
          `<input type="number" data-aprop="${key}" value="${c[key] ?? def}" step="any" ${dis(outOn)} ${extra || ""}></div></div>`
        : "";
      h += numRow("操作数", "operand", "");
      if (pfHas("upper") && pfHas("lower")) {
        h += `<div class="row"><div class="field" style="flex:1 1 0;min-width:0"><label>上限</label>` +
          `<input type="number" data-aprop="upper" value="${c.upper ?? ""}" step="any" ${dis(outOn)}></div>` +
          `<div class="field" style="flex:1 1 0;min-width:0"><label>下限</label>` +
          `<input type="number" data-aprop="lower" value="${c.lower ?? ""}" step="any" ${dis(outOn)}></div></div>`;
      } else {
        h += numRow("上限", "upper", "");
        h += numRow("下限", "lower", "");
      }
      if (pfHas("delay") || pfHas("interval")) {
        h += `<div class="row"><div class="field" style="flex:1 1 0;min-width:0"><label>迟滞时间(×0.1秒)</label>` +
          `<input type="number" data-aprop="delay" value="${c.delay ?? 5}" min="0" ${dis(outOn)}></div>` +
          `<div class="field" style="flex:1 1 0;min-width:0"><label>执行间隔(×0.1秒)</label>` +
          `<input type="number" data-aprop="interval" value="${c.interval ?? 1}" min="0" ${dis(outOn)}></div></div>`;
      }
      h += `</div>`;
    }

    // —— 安全属性（2026-11-23 设计要求：动画显示只有可见度，无安全属性 → 按 FUNC_CAP.sec 渲染）——
    if (funcCap(c).sec) {
      h += `<div class="group"><div class="g-title">安全属性</div>`;
      h += `<div class="field wide"><label>使能表达式</label><div class="row"><input data-prop="enabledExpression" value="${esc(c.enabledExpression || "")}" placeholder="为空=始终可用"></div></div>`;
      h += `<div class="field wide"><label>表达式取反</label><div class="vstack"><label class="radio"><input type="checkbox" data-prop="enabledInvert" ${c.enabledInvert ? "checked" : ""}>表达式为真时失效（取反）</label></div></div>`;
      h += `<div class="field wide vtop"><label>失效样式</label><div class="vstack">
          ${[["0", "构件不可见"], ["1", "变灰不可用"], ["2", "加禁用图标"]].map(([v, t]) =>
            `<label class="radio"><input type="radio" name="asec-bstyle" value="${v}" ${(c.disabledAppearance ?? 0) === +v ? "checked" : ""} data-prop="disabledAppearance">${t}</label>`).join("")}
        </div></div>`;
      h += `</div>`;
    }
    return h;
  }

  function renderFuncTab(c) {
    const cap = funcCap(c);
    const acts = actsOf(c);
    const others = otherActs(c);
    const disAttr = (on) => on ? "" : "disabled";   // 未勾选：参数区照常显示但置灰禁改
    let h = "";
    function unitField(isString){
      const unit = c.unit ?? c.nativeInputUnit ?? c.nativeOutputUnit ?? "";
      const show = !isString && (c.showUnit ?? Boolean(unit));
      return `<div class="field wide"><label class="func-item ${isString?"dis":""}"><input type="checkbox" data-unit-visible ${disAttr(!isString)} ${show?"checked":""}>单位</label>
        <div class="row"><input data-unit-text ${disAttr(!isString)} aria-label="单位文字" value="${esc(unit)}"></div></div>`;
    }

    // ① 显示输出（标签：运行时显示变量值；2026-11-20 从基础页移入功能页）
    if (cap.output) {
      const _o = outOf(c);
      const on = _o.on;
      const otype = _o.type;
      // 2026-11-22 设计要求：只保留一个「表达式」输入（可常量 / 可变量 / 可表达式），
      // 不再单列「变量」下拉；老工程JSON只有 displayVar 时用其值回填，避免丢数据。
      const exprVal = (_o.expr != null && _o.expr !== "") ? _o.expr : (_o.var || "");
      h += `<div class="group"><div class="g-title">显示输出 <label class="func-item"><input type="checkbox" ${on ? "checked" : ""} data-func="output"></label></div>`;
      h += `<div class="field wide ${on ? "" : "dis"}"><label>表达式</label><div class="row"><input data-prop="expression" value="${esc(exprVal)}" ${disAttr(on)} placeholder="常量 / 变量 / 表达式"></div></div>`;
      h+=unitField(otype==="string");
      // 2026-11-22 设计要求：按 MCGS 原生「显示类型」三项 = 开关 / 数值 / 字符串
      // 内部值 switch/number/string（与 native fields[0] 0/1/2 对应）。
      const _otOpts = [["switch", "开关"], ["number", "数值"], ["string", "字符串"]];
      h+=`<div class="field wide vtop label-output-choice ${on?"":"dis"}"><label>类型</label><div class="choice-row label-type-choices">`+
        _otOpts.map(([v,label])=>`<label class="radio"><input type="radio" name="label-output-type" data-prop="outputType" value="${v}" ${otype===v?"checked":""} ${disAttr(on)}>${label}</label>`).join("")+`</div></div>`;
      if (otype === "switch") {
        h += `<div class="field wide ${on ? "" : "dis"}"><label>关/开文本</label><div class="row">` +
          `<input class="mini-in" data-prop="offText" value="${esc(_o.offText)}" placeholder="关" ${disAttr(on)}>` +
          `<input class="mini-in" data-prop="onText" value="${esc(_o.onText)}" placeholder="开" ${disAttr(on)}></div></div>`;
      }
      if(otype === "number"){
        const format=+(c.numberFormat??3);
        h+=`<div class="field wide vtop label-output-choice ${on?"":"dis"}"><label>数据格式</label><div class="vstack label-number-format">`;
        h+=`<div class="choice-row label-numeric-kind">${[[0,"整数"],[3,"浮点数"]].map(([v,label])=>`<label class="radio"><input type="radio" name="label-numeric-kind" data-prop="numberFormat" value="${v}" ${(v===3?format===3:format!==3)?"checked":""} ${disAttr(on)}>${label}</label>`).join("")}</div>`;
        if(format!==3){
          h+=`<div class="choice-row label-integer-radix">${[[0,"十进制"],[1,"十六进制"],[2,"二进制"]].map(([v,label])=>`<label class="radio"><input type="radio" name="label-number-format" data-prop="numberFormat" value="${v}" ${v===format?"checked":""} ${disAttr(on)}>${label}</label>`).join("")}</div>`;
        }
        if(format===3){
          h+=floatFormatFields(c,on,disAttr);
        }
        h+=`</div></div>`;
      }
      // 类型匹配检查（常量+变量都查，2026-11-22）
      {
        const issues = outputTypeIssues(exprVal, otype);
        if (issues.length) h += `<div class="insp-inline-err insp-type-err">类型不匹配：${esc(issues.join("；"))}</div>`;
      }
      h += `</div>`;
    }

    // ② 操作属性 + 安全属性（输入框；常驻。2026-11-21 二次定稿：类型按变量表字段判定；
    //    范围分两行；数据格式按类型分组显示各自参数；勾选一律单列）
    // ③ 安全属性（标准按钮）已在下方「标准按钮」专属块渲染（2026-11-21 设计要求指出重复渲染，此处删除）

    if (cap.input) {
      const vk = (project.variables || []).find(v => v.name === c.inputVar);
      // 2026-11-22 设计要求：变量为空时按「浮点数」给默认指引（此前默认整数）；
      // 类型由变量表自动匹配：整数 / 浮点数 / 字符串。
      const vkKind = vk ? varKindOf(vk) : 2;          // 1整数 2浮点 3字符串
      const isFloat = vkKind === 2, isStr = vkKind === 3;
      const nf = +((c.numberFormat ?? 0));
      const ewhen = +(c.enabledWhen ?? 0);
      const dstyle = +(c.disabledStyle ?? 0);
      const vkName = c.inputVar || "";
      // 2026-11-22 设计要求：没变量时徽标显示「无变量」；有名字但查不到显示「未定义」。
      const vkTypeText = vk ? ({ 1: "整数", 2: "浮点数", 3: "字符串" }[vkKind] || "整数")
        : (vkName ? "未定义" : "无变量");
      // —— 操作属性 ——
      h += `<div class="group"><div class="g-title">操作属性</div>`;
      h += `<div class="field wide"><label>变量</label><div class="row" style="align-items:center;gap:6px">` +
        `<input type="text" data-prop="inputVar" value="${esc(vkName)}" placeholder="变量名" style="flex:1;min-width:0">` +
        `<span class="vk-badge ${vk ? "" : "none"}">${vkTypeText}</span>` +
        `</div></div>`;
      h+=unitField(vkKind===3);
      // 输入范围：整数/浮点数有，字符串没有（2026-11-22 设计要求）
      if (!isStr) {
        h += `<div class="field wide"><label>最小值</label><div class="row"><input type="number" data-prop="minValue" value="${c.minValue ?? -10000000}" step="any"></div></div>`;
        h += `<div class="field wide"><label>最大值</label><div class="row"><input type="number" data-prop="maxValue" value="${c.maxValue ?? 10000000}" step="any"></div></div>`;
      }
      h += `<div class="field wide vtop label-output-choice"><label>数据格式</label><div class="vstack label-number-format">`;
      if (isStr) {
        h += `<span class="fmt-static">字符串（无格式参数）</span>`;
      } else if (isFloat) {
        h += `<label class="radio"><input type="radio" name="numfmt" checked disabled>浮点数</label>`;
        h += floatFormatFields(c,true,disAttr);
      } else {
        h += `<label class="radio"><input type="radio" name="numfmt" value="0" ${nf === 0 ? "checked" : ""} data-prop="numberFormat">十进制</label>`;
        h += `<label class="radio"><input type="radio" name="numfmt" value="1" ${nf === 1 ? "checked" : ""} data-prop="numberFormat">十六进制</label>`;
        h += `<label class="radio"><input type="radio" name="numfmt" value="2" ${nf === 2 ? "checked" : ""} data-prop="numberFormat">二进制</label>`;
      }
      h += `</div></div>`;
      h += `</div>`;
      // —— 安全属性 ——
      h += `<div class="group"><div class="g-title">安全属性</div>`;
      h += `<div class="field wide"><label>使能表达式</label><div class="row"><input data-prop="enabledExpression" value="${esc(c.enabledExpression || "")}" placeholder="为空=始终可用"></div></div>`;
      h += `<div class="field wide vtop"><label>条件</label><div class="vstack">
        <label class="radio"><input type="radio" name="ewhen" value="0" ${ewhen === 0 ? "checked" : ""} data-prop="enabledWhen">表达式为0时构件失效</label>
        <label class="radio"><input type="radio" name="ewhen" value="1" ${ewhen === 1 ? "checked" : ""} data-prop="enabledWhen">表达式非0时构件失效</label>
      </div></div>`;
      h += `<div class="field wide vtop"><label>失效样式</label><div class="vstack">
        ${[["0", "构件不可见"], ["1", "变灰不可用"], ["2", "加禁用图标"]].map(([v, t]) =>
          `<label class="radio"><input type="radio" name="dstyle" value="${v}" ${dstyle === +v ? "checked" : ""} data-prop="disabledStyle">${t}</label>`).join("")}
      </div></div></div>`;
    }

    // ②½ 标准按钮：操作属性分「抬起动作 / 按下动作」（2026-11-21 设计要求：当前实现只做抬起，按下预留）；
    //    工程JSON统一 actions 数组：[{action:"openWindow",target:窗口名} | {action:"set1",target:变量,bit:N,constant?}]
    if (c.kind === "标准按钮") {
      const relActs = (c.actions || []).slice();      // 抬起动作（actions = 抬起）
      const getA = (t) => relActs.find(a => a && (a.action === t || a.action === t.replace("Window", "_window")));
      const owA = getA("openWindow"), cwA = getA("closeWindow"), daA = getA("set1") || getA("set0") || getA("invert") || getA("press_release_1_0") || getA("press_release_0_1");
      const winOptsFor = (sel) => orderedWindows().map(w =>
        `<option value="${esc(w.name)}" ${sel === w.name ? "selected" : ""}>${esc(w.name)}</option>`).join("");
      const DOPTS = [["set1", "置 1"], ["set0", "清 0"], ["invert", "取反"],
        ["press_release_1_0", "按1松0"], ["press_release_0_1", "按0松1"]];
      const grp = (title, disabled) => {
        const d = disabled ? ` disabled title="待开放"` : "";
        return { open: `<div class="group"><div class="g-title">${title}</div>`, chk: (t, attr, on) =>
          `<label class="radio"><input type="checkbox" ${attr} ${on ? "checked" : ""}${d}>${t}</label>` };
      };
      // —— 抬起动作（2026-11-21 设计要求：无解释文字、无“按钮动作”标签、行排版）——
      h += `<div class="group"><div class="g-title">抬起动作</div><div class="vstack" style="gap:7px">`;
      h += `<label class="radio"><input type="checkbox" data-ra-chk="openWindow" ${owA ? "checked" : ""}>打开窗口</label>`;
      if (owA) h += `<div class="row"><select data-ra-win="openWindow" style="flex:1">${winOptsFor(owA.target)}</select></div>`;
      h += `<label class="radio"><input type="checkbox" data-ra-chk="closeWindow" ${cwA ? "checked" : ""}>关闭窗口</label>`;
      if (cwA) h += `<div class="row"><select data-ra-win="closeWindow" style="flex:1">${winOptsFor(cwA.target)}</select></div>`;
      h += `<label class="radio"><input type="checkbox" data-ra-chk="data" ${daA ? "checked" : ""}>数据对象值操作</label>`;
      if (daA) {
        h += `<div class="row"><select data-ra-op style="flex:0 0 110px">${DOPTS.map(([v, t]) => `<option value="${v}" ${(daA.action || "set1") === v ? "selected" : ""}>${t}</option>`).join("")}</select>` +
          `<input data-ra-var value="${esc(daA.target || "")}" placeholder="变量名" style="flex:1;min-width:0"></div>`;
        // 接位操作（对照 MCGS 原厂）：勾选后「指定位」可填变量或数字，只能填一个
        h += `<label class="radio"><input type="checkbox" data-ra-bitop ${daA.bit != null ? "checked" : ""}>接位操作</label>`;
        if (daA.bit != null) {
          h += `<div class="row"><span class="mini-lab" style="white-space:nowrap;flex:0 0 auto">指定位: 变量或数字</span>` +
            `<input data-ra-bit value="${esc(String(daA.bit))}" placeholder="0–31" style="flex:1;min-width:0"></div>`;
        }
      }
      h += `</div></div>`;
      // 脚本程序
      h += `<div class="group"><div class="g-title">脚本程序</div>`;
      h += renderScriptField("releaseScript", "抬起脚本", {value:c.releaseScript});
      h += renderScriptField("pressScript", "按下脚本", {value:c.pressScript}) + `</div>`;
      // 安全属性
      h += `<div class="group"><div class="g-title">安全属性</div>`;
      h += `<div class="field wide"><label>使能表达式</label><div class="row"><input data-prop="enabledExpression" value="${esc(c.enabledExpression || "")}" placeholder="为空=始终可用"></div></div>`;
      h += `<div class="field wide"><label>表达式取反</label><div class="vstack"><label class="radio"><input type="checkbox" data-prop="enabledInvert" ${c.enabledInvert ? "checked" : ""}>表达式为真时失效（取反）</label></div></div>`;
      h += `<div class="field wide vtop"><label>失效样式</label><div class="vstack">
        ${[["0", "构件不可见"], ["1", "变灰不可用"], ["2", "加禁用图标"]].map(([v, t]) =>
          `<label class="radio"><input type="radio" name="bstyle" value="${v}" ${(c.disabledAppearance ?? 0) === +v ? "checked" : ""} data-prop="disabledAppearance">${t}</label>`).join("")}
      </div></div></div>`;
    }

    // ③ 按钮动作（图形类）——勾选在标题行；三项动作常态展示（未勾选整层置灰）。
    //    主勾选=启用/停用（actions=null 停用 / [] 启用未勾任何项 / 非空=动作集），不自动勾单项。
    if (cap.click && c.kind !== "标准按钮") {   // 标准按钮走「操作属性」（抬起/按下），不用图形动作块
      const on = Array.isArray(c.actions);
      const lock = others.length > 0;
      h += `<div class="group"><div class="g-title">按钮动作 <label class="func-item"><input type="checkbox" ${lock ? "disabled" : ""} ${on ? "checked" : ""} data-func="click"></label></div>`;
      const rowEn = on || lock;                     // 停用 → 三项整层置灰禁改
      const winOpts = orderedWindows().map(w =>
        `<option value="${esc(w.name)}" data-wid="${w.wid != null ? w.wid : ""}">${esc(w.name)}</option>`).join("");
      CLICK_TYPES.forEach(([type, label]) => {
        const a = actOf(c, type);
        const itemEn = rowEn && !!a;                // 单项未勾 → 该行参数置灰
        h += `<div class="field wide ${rowEn ? "" : "dis"}"><label class="fchk"><input type="checkbox" data-func-act="${type}" ${rowEn ? "" : "disabled"} ${a ? "checked" : ""}>${label}</label>`;
        if (type === "data") {
          // op 兜底：工程JSON里存在 UI 未提供的操作（旧数据）时显示原值，避免误改
          const _op = a && (a.action || a.op);
          const opUnknown = _op && !DATA_OPS.some(([v]) => v === _op);
          h += `<div class="row"><select data-func-arg="${type}.op" ${itemEn ? "" : "disabled"}>` +
            DATA_OPS.map(([v, t]) => `<option value="${v}" ${_op === v ? "selected" : ""}>${t}</option>`).join("") +
            (opUnknown ? `<option value="${esc(_op)}" selected>${esc(_op)}</option>` : "") +
            `</select></div></div>`;
          // 变量为输入形式（2026-11-20 设计要求）：与动作行同层（不能嵌在动作行 grid 里，否则被压进 112px 列）
          h += `<div class="field wide sub ${rowEn ? "" : "dis"}"><label>变量</label>` +
            `<div class="row"><input type="text" data-func-arg="data.var" value="${esc(a ? (a.target ?? a.var ?? "") : "")}" ${itemEn ? "" : "disabled"} placeholder="变量名（如：整数）"></div></div>`;
        } else {
          const _wt = a ? (a.target ?? a.window ?? "") : "";
          h += `<div class="row"><select data-func-arg="${type}.window" ${itemEn ? "" : "disabled"}>` +
            `<option value="">（选择窗口）</option>` + winOpts.replace(
              `value="${esc(_wt)}"`,
              `value="${esc(_wt)}" selected`) + `</select></div></div>`;
        }
      });
      others.forEach(a => {
        const desc = a.type === "exit" ? "退出运行系统" : a.type === "strategy" ? "执行运行策略块"
                   : a.type === "printWindow" ? "打印用户窗口" : a.type;
        h += `<div class="hint">🔒 保留动作：${esc(desc)}</div>`;
      });
      h += `</div>`;
    }

    // ④ 可见度（按表达式控制显示/隐藏）——mode 单选常态可选；表达式默认为空
    //    行结构与动作行完全一致：label + .row 包裹控件（起点/高度自然对齐）
    if (cap.visible) {
      const vis = c.visibility || null;
      const visMode = vis ? (+vis.mode || 0) : (+((document.querySelector('input[name="vismode"]:checked') || {}).value || 0));
      // 设计要求常驻无勾选：动画显示可见度、百分比填充可见度。
      // 标签/矩形/圆角矩形/椭圆/直线/位图/输入框等=勾选式。
      const always = ["动画显示", "百分比填充", "报警条"].includes(c.kind);
      const title = always ? `可见度` : `可见度 <label class="func-item"><input type="checkbox" ${vis ? "checked" : ""} data-func="visible"></label>`;
      const en = always || !!vis;   // 常驻模式表达式常可编辑
      h += `<div class="group"><div class="g-title">${title}</div>`;
      h += `<div class="field wide ${en ? "" : "dis"}"><label>表达式</label>` +
        `<div class="row"><input data-prop="visibility.expression" value="${esc(vis ? vis.expression || "" : "")}" ${disAttr(en)} placeholder="如：整数 &gt; 0"></div></div>`;
      h += `<div class="field wide"><label>非零时</label><div class="row">
        <label class="radio"><input type="radio" name="vismode" value="0" ${visMode === 0 ? "checked" : ""} data-prop="visibility.mode">构件可见</label>
        <label class="radio"><input type="radio" name="vismode" value="1" ${visMode === 1 ? "checked" : ""} data-prop="visibility.mode">构件不可见</label>
      </div></div>`;
      h += `</div>`;
    }

    // ④½ 组合框安全属性（常驻，2026-11-22 样本实证）：条件 + 失效样式
    if (cap.comboSec) {
      const cwhen = +(c.enabledWhen ?? 0), cstyle = +(c.disabledStyle ?? 0);
      h += `<div class="group"><div class="g-title">安全属性</div>`;
      h += `<div class="field wide"><label>使能表达式</label><div class="row"><input data-prop="enabledExpression" value="${esc(c.enabledExpression || "")}" placeholder="为空=始终可用"></div></div>`;
      h += `<div class="field wide vtop"><label>条件</label><div class="vstack">
        <label class="radio"><input type="radio" name="cwhen" value="0" ${cwhen === 0 ? "checked" : ""} data-prop="enabledWhen">表达式为0时构件失效</label>
        <label class="radio"><input type="radio" name="cwhen" value="1" ${cwhen === 1 ? "checked" : ""} data-prop="enabledWhen">表达式非0时构件失效</label>
      </div></div>`;
      h += `<div class="field wide vtop"><label>失效样式</label><div class="vstack">
        ${[["0", "构件不可见"], ["1", "变灰不可用"], ["2", "加禁用图标"]].map(([v, t]) =>
          `<label class="radio"><input type="radio" name="cstyle" value="${v}" ${cstyle === +v ? "checked" : ""} data-prop="disabledStyle">${t}</label>`).join("")}
      </div></div></div>`;
    }

    // ⑤ 动画类变量功能（变量显示 / 变量设置 / 安全属性）
    if (cap.bind || cap.abtn) h += renderAnimFunc(c);

    if (!h) return `<div class="func-page"><div class="hint">无可编辑功能</div></div>`;
    // 2026-11-22 设计要求：可见度 / 安全属性统一排功能页最下面，不放最上面。
    // 用 DOM 重排把这两类 group 移到末尾（节点移动不丢事件；事件在后段 rebind）。
    const _tmp = document.createElement('div');
    _tmp.innerHTML = h;
    const _tail = [..._tmp.children].filter(g => {
      const t = g.querySelector('.g-title');
      if (!t) return false;
      const txt = t.textContent.trim();
      return txt === '可见度' || txt === '安全属性';
    });
    _tail.forEach(g => { _tmp.removeChild(g); _tmp.appendChild(g); });
    return `<div class="func-page">${_tmp.innerHTML}</div>`;
  }

  function varSelectHtml(prop, cur, enabled, dataAttr) {
    const vs = project.variables || [];
    const attr = dataAttr ? `${dataAttr}="${prop}"` : `data-prop="${prop}"`;
    // 旧工程JSON里可能存了表达式（不在变量表）→ 保留一个只读兜底选项，避免静默丢值
    const missing = cur && !vs.some(v => v.name === cur);
    return `<select ${attr} ${enabled ? "" : "disabled"}>` +
      `<option value="">（选择变量）</option>` +
      (missing ? `<option value="${esc(cur)}" selected>${esc(cur)}（原值）</option>` : "") +
      vs.map(v => `<option value="${esc(v.name)}" ${v.name === cur ? "selected" : ""}>${esc(v.name)}</option>`).join("") +
      `</select>`;
  }

  function renderStateTab(c){
    // 分段状态已并入基础页「分段状态」组（2026-11-22 设计要求：重叠构件下方不再重复显示）
    return "";
  }
  // 属性面板输入框在失焦时才 change；点画布/树/工具栏前先强制 blur，
  // 否则"改完直接点画布"会丢掉这次修改。放在捕获阶段，保证先于点击处理。
  // ---------- 项目切换（2026-11-21 设计要求：单端口 + 项目热切换 + 系统文件对话框选 JSON） ----------
  async function renderProjectName(openId){
    const nameEl=$("#proj-name");
    const setName=(name,path=name)=>{
      const suffix=/\.json$/i.exec(name)?.[0] || "";
      nameEl.textContent=suffix?name.slice(0,-suffix.length):name;
      $("#proj-extension").textContent=suffix;
      nameEl.closest(".project-heading").title=path;
    };
    setName(project.project?.name || "…");
    try{
      const result=await api("/api/projects");
      if(openId!==openedProjectId) return;
      const name=result.current_spec?.split(/[\\/]/).pop() || result.project_name;
      if(name) setName(name,result.current_spec || name);
      $("#editor-version").textContent=result.editor_version || "";
    }catch(_) { /* Keep the project JSON name if the project list is unavailable. */ }
  }
  function bindProjectSwitcher(){
    $("#btn-close-project").onclick=async()=>{
      $("#project-menu").open=false;
      const openId=openedProjectId;
      const ok=await confirmModal("关闭当前项目？\n\n修改会保存到工程 JSON。");
      if(!ok || !await flushPatches()) return;
      try{
        const r=await api("/api/project/close",{expect_open_id:openId});
        if(!r.ok) throw new Error(r.error||"关闭失败");
        toast("已关闭项目");
        setTimeout(()=>location.reload(),500);
      }catch(e){ toast(e.message,true); }
    };
  }

  const syncStates = {
    json: "JSON 已修改", mcp: "MCP 已修改", review: "缺少共同基线",
    conflict: "两边都已修改", blocked: "当前无法安全同步",
  };

  function renderSyncRows(container, rows, showValues = true) {
    const valueText = (value) => value === null ? "无" : value === true ? "存在" :
      value === "" ? "空" : typeof value === "string" ? value : JSON.stringify(value);
    const saveNames = { save_period: "周期", save_space_on: "限制容量", save_space: "容量" };
    const sideText = (value, settings) => [valueText(value), ...Object.entries(settings || {}).map(([key, val]) =>
      `${saveNames[key]} ${key === "save_space_on" ? (val ? "启用" : "关闭") : valueText(val)}`)].join(" · ");
    const stateText = row => row.state === "json" && row.path[0] === "variable" &&
      row.path.at(-1) === "variable" ? "增量时补建" : syncStates[row.state] || "";
    const grouped = new Map();
    const entries = rows.flatMap((row, index) => {
      if (!row.compact) return [{row, index}];
      const key = JSON.stringify(row.path.slice(0, -1));
      if (!grouped.has(key)) grouped.set(key, []);
      grouped.get(key).push({row, index});
      return [];
    });
    const describe = (row, side) => {
      const value = row[side];
      if (row.structure === "add" && side === "mcp") {
        return row.path[0] === "window" ? `窗口，${value.controls.length} 个构件` : value.kind;
      }
      switch (row.path.at(-1)) {
        case "inputRange": return `下限 ${value.minValue} · 上限 ${value.maxValue}`;
        case "security": {
          if (!value.enabledExpression) return "始终可用";
          const input = "enabledWhen" in value;
          const when = input ? (value.enabledWhen ? "非 0" : "为 0") : (value.enabledInvert ? "为真" : "为假");
          const style = ["构件不可见", "变灰不可用", "加禁用图标"][input ? value.disabledStyle : value.disabledAppearance];
          return `${value.enabledExpression} · ${when}时失效 · ${style}`;
        }
        case "displayBinding": {
          if (!value.binding) return "未绑定";
          const bit = value.display_bit ?? value.bit;
          return `${value.binding} · ${bit == null ? "数值显示" : `位显示（第 ${bit} 位）`}`;
        }
        default: return sideText(value, row[`${side}_save`]);
      }
    };
    const functionRows = entries.map(({row, index}) => `
      <div class="mcp-sync-row">
        <strong>${esc((row.kind && row.path[0] === "control" ? [row.path[1], row.kind, row.path[2], row.title] :
          [...row.path.slice(1, -1), row.title]).join(" / "))}</strong>
        <span class="hint"> · ${esc(row.structure === "add" ? "MCP 新增" : row.structure === "remove" ? "MCP 已删除" : stateText(row))}</span>
        ${showValues ?
          `<div class="mcp-sync-values">JSON：${esc(describe(row, "json"))}<br>MCP：${esc(row.state === "blocked" && row.mcp === null ? "无法识别该项" : describe(row, "mcp"))}</div>` : ""}
        ${row.can_import ? `<label><input type="checkbox" data-mcp-import="${index}"> ${row.structure === "remove" ? "从 JSON 删除" : row.structure === "add" ? "添加到 JSON" : "同步到 JSON"}</label>` : ""}
        ${row.can_export && row.state !== "json" ? `<label><input type="checkbox" data-mcp-export="${index}"> 采用 JSON</label>` : ""}
        ${!row.can_import && !row.can_export ? '<span class="hint">仅显示差异</span>' : ""}
      </div>`);
    const layoutRows = [...grouped.values()].map(items => {
      const first = items[0].row;
      const choices = items.filter(({row}) => row.can_import).map(({index}) => index);
      const title = [...first.path.slice(1, -1), "界面与布局"].join(" / ");
      const names = items.map(({row}) => row.title).join("、");
      return `<div class="mcp-sync-row mcp-sync-compact">
        <div><strong>${esc(title)}</strong>${choices.length ? ` <label><input type="checkbox" data-mcp-import="${choices.join(",")}" aria-label="${esc(title)} 同步到 JSON"> 同步到 JSON</label>` : ""}</div>
        <details><summary>${esc(names)}</summary>${items.map(({row}) =>
          `<div>${esc(row.title)}：${esc(valueText(row.json))} → ${esc(valueText(row.mcp))}</div>`).join("")}</details>
      </div>`;
    });
    container.innerHTML = [...functionRows, ...layoutRows].join("");
    for (const row of container.querySelectorAll(".mcp-sync-row")) {
      const inputs = [...row.querySelectorAll("input")];
      for (const input of inputs) input.onchange = () => {
        if (input.checked) inputs.filter(el => el !== input).forEach(el => { el.checked = false; });
      };
    }
  }

  function selectedSyncRows(container, rows, direction) {
    const attr = "data-mcp-" + direction;
    return [...container.querySelectorAll("[" + attr + "]:checked")]
      .flatMap(el => el.getAttribute(attr).split(",").map(index => rows[Number(index)].id));
  }

  async function importMcpSections(sync, sections) {
    if (!sections.length) {
      toast("请先选择要全量同步的部分", true);
      return false;
    }
    try {
      const items = sync.rows.filter(row => row.can_import &&
        sections.includes(row.path[0] === "variable" ? "variables" : "windows")).map(row => row.id);
      const result = await api("/api/sync_from_mcp", {token:sync.token, sections, items, expect_open_id:sync.openId});
      await refresh(true);
      toast(result.warning || "已同步到 JSON", !!result.warning);
      return true;
    } catch (error) {
      toast(error.message, true);
      return false;
    }
  }

  function outputSyncSummary(before, after) {
    if (!before || !after) return after ? "启用显示输出" : "关闭显示输出";
    const fields = [];
    if (before.expression !== after.expression) fields.push("表达式修改");
    if (before.outputType !== after.outputType) fields.push("输出类型修改");
    if ((before.offText || "") !== (after.offText || "") || (before.onText || "") !== (after.onText || "")) {
      fields.push("关或开文本修改");
    }
    if ((before.numberFormat ?? 3) !== (after.numberFormat ?? 3)) fields.push("数值格式修改");
    const beforeNatural = before.naturalDecimal ?? true;
    const afterNatural = after.naturalDecimal ?? true;
    if (beforeNatural !== afterNatural) {
      fields.push(afterNatural ? "改为自然小数" : `改为固定 ${after.decimals ?? 2} 位小数`);
    } else if (!afterNatural && (before.decimals ?? 2) !== (after.decimals ?? 2)) {
      fields.push(`小数位 ${before.decimals ?? 2} → ${after.decimals ?? 2}`);
    }
    if (!afterNatural && (before.roundHalf ?? true) !== (after.roundHalf ?? true)) {
      fields.push((after.roundHalf ?? true) ? "启用四舍五入" : "关闭四舍五入");
    }
    if (afterNatural && (before.maxSignificantDigits ?? 0) !== (after.maxSignificantDigits ?? 0)) {
      fields.push(`最大有效位数 ${before.maxSignificantDigits ?? 0} → ${after.maxSignificantDigits ?? 0}`);
    }
    if ((before.minIntegerDigits || 1) !== (after.minIntegerDigits || 1)) fields.push(`最小整数位数 ${before.minIntegerDigits??1} → ${after.minIntegerDigits??1}`);
    return fields.length ? `显示输出 · ${fields.join("、")}` : "显示输出修改";
  }

  function unsupportedSummary(windows) {
    if (!windows.length) return "";
    const count = windows.reduce((total, window) => total + window.controls.length, 0);
    return `<details class="bulk-sync-unsupported">
      <summary>不支持的构件 <span class="hint">${count} 个 · ${windows.length} 个窗口</span></summary>
      <p class="hint">画布用空白标签占位。</p>
      ${windows.map(({name, controls}) => `<section class="unsupported-window">
        <h4>${esc(name)} <span class="hint">${controls.length} 个</span></h4>
        <ul>${controls.map(({name, parents}) => `<li>${esc(name)}${parents.length
          ? ` <span class="hint">（所属组合：${esc(parents.join(" → "))}）</span>` : ""}</li>`).join("")}</ul>
      </section>`).join("")}
    </details>`;
  }

  function bulkSyncSection(section, title, rows, unreadable = [], unsupported = []) {
    const actionable = rows.filter(row => row.can_import);
    const changes = {remove:[], change:[], add:[]};
    const layout = new Map();
    const label = row => (row.kind ? [row.path[1], row.kind, row.path[2]] : row.path.slice(1, -1)).join(" / ");
    for (const row of actionable) {
      const whole = row.path.at(-1) === "variable";
      const action = row.structure || row.operation || (whole && row.json === null ? "add" : "change");
      const category = action === "remove" || action === "add" ? action : "change";
      const path = label(row);
      if (row.path.at(-1) === "controlOrder") {
        const conflict = row.state === "conflict" ? " <strong>JSON 与 MCP 均已修改</strong>" : "";
        changes.change.push(`<li>${esc(path)} <span class="hint">${esc(row.order_summary || "调整构件层级")}</span>${conflict}</li>`);
        continue;
      }
      if (category === "change" && row.compact && row.state !== "conflict") {
        if (!layout.has(path)) layout.set(path, new Set());
        layout.get(path).add(row.title);
        continue;
      }
      const before = row.operation === "replace_type" ? row.json : exportValue(row.json);
      const after = row.operation === "replace_type" ? row.mcp.type : exportValue(row.mcp);
      const detail = row.compact ? ` <span class="hint">${esc(row.title)}修改</span>` :
        row.structure || action === "add" || action === "remove" ? "" :
        row.path.at(-1) === "output" ? ` <span class="hint">${esc(outputSyncSummary(row.json, row.mcp))}</span>` :
        ` <span class="hint">${esc(row.operation === "replace_type" ? "变量类型" : row.title)} · ${esc(before)} → ${esc(after)}</span>`;
      const conflict = row.state === "conflict" ? " <strong>JSON 与 MCP 均已修改</strong>" : "";
      changes[category].push(`<li>${esc(path)}${detail}${conflict}</li>`);
    }
    for (const [path, fields] of layout) {
      changes.change.push(`<li>${esc(path)} <span class="hint">${esc([...fields].join("、"))}修改</span></li>`);
    }
    const blocked = [...rows.filter(row => !row.can_import).map(row => `${label(row)} / ${row.title}${row.reason ? ` · ${row.reason}` : ""}`), ...unreadable];
    if (!actionable.length && !blocked.length && !unsupported.length) return "";
    const show = [["remove", "将从 JSON 删除"], ["change", "将修改"], ["add", "将新增"]];
    return `<section class="bulk-sync-section">
      <div class="bulk-sync-heading">${actionable.length ?
        `<label><input type="checkbox" data-sync-section="${section}"><strong>${esc(title)}</strong></label>` :
        `<strong>${esc(title)}</strong>`}</div>
      ${show.filter(([key]) => changes[key].length).map(([key, name]) =>
        `<details class="bulk-sync-${key}" ${key === "remove" ? "open" : ""}><summary>${name} ${changes[key].length} 项</summary><ul>${changes[key].join("")}</ul></details>`).join("")}
      ${blocked.length ? `<details><summary>只读差异 ${blocked.length} 项</summary><ul>${blocked.map(item => `<li>${esc(item)}</li>`).join("")}</ul></details>` : ""}
      ${unsupportedSummary(unsupported)}
    </section>`;
  }

  function showPendingExport(openId){
    const mask=document.createElement("div");
    mask.className="modal-mask";
    mask.innerHTML=`<div class="modal-box mcp-sync-modal" role="dialog" aria-modal="true" aria-labelledby="pending-export-title">
      <div class="mb-title" id="pending-export-title">工程内容不一致</div>
      <div class="mb-body">当前 JSON 有尚未导出至 MCP 的修改。编辑内容已保存，可先查看差异或稍后处理。</div>
      <div class="mb-actions"><button data-preview>查看差异</button><button class="mb-cancel">稍后处理</button>
      <button class="primary">增量导出</button></div></div>`;
    const close=()=>mask.remove();
    mask.querySelector(".mb-cancel").onclick=close;
    for(const button of mask.querySelectorAll("[data-preview],.primary")){
      button.onclick=()=>{
        close();
        if(openedProjectId===openId) openExportDialog({previewOnly:button.hasAttribute("data-preview"),incrementalOnly:true});
      };
    }
    document.body.appendChild(mask);
    mask.querySelector(".mb-cancel").focus();
  }

  async function openMcpSyncDialog(openId, {automatic=false}={}) {
    try {
      const response = await api("/api/check_mcp", {bulk:true, automatic, expect_open_id:openId});
      if (openId !== openedProjectId || response.skipped) return;
      if (typeof response.mcp_pending === "boolean") setMcpPending(response.mcp_pending);
      const noMcp = response.diff?.has_mcp === false;
      const compareError = response.sync?.error ||
        (!noMcp && !response.diff?.comparison_ok ? response.diff?.summary || "无法核对 MCP" : "");
      const rows = compareError ? [] : response.sync?.rows || [];
      const mcpWindows = response.diff?.windows?.only_mcp || [];
      const typeMap = response.diff?.controls?.types?.mcp || {};
      const controlPath = item => [item.window, typeMap[item.window]?.[item.control] || "构件", item.control].join(" / ");
      const mcpControls = response.diff?.controls?.only_mcp || [];
      const selectable = new Set(rows.filter(row => row.structure === "add").map(row => JSON.stringify(row.path.slice(1, -1))));
      const pairedNames = new Set(Object.keys(response.sync?.renames || {}));
      const extraWindows = mcpWindows.filter(name => !pairedNames.has(name) && !selectable.has(JSON.stringify([name])));
      const extraControls = mcpControls.filter(item => !selectable.has(JSON.stringify([item.window, item.control])) &&
        (!mcpWindows.includes(item.window) || extraWindows.includes(item.window)));
      const onlyPending = automatic && response.mcp_pending && !rows.length &&
        !extraWindows.length && !extraControls.length && !response.unknown_source && !compareError;
      if(onlyPending && !noMcp && response.json_pending){
        showPendingExport(openId);
        return;
      }
      const unsupported = onlyPending ? [] : unsupportedControlRows(project.windows);
      const windows = bulkSyncSection("windows", "用户窗口", rows.filter(row => row.path[0] !== "variable"),
        [...extraWindows.map(name => `窗口 / ${name}`), ...extraControls.map(controlPath)], unsupported);
      const variables = bulkSyncSection("variables", "实时数据库", rows.filter(row => row.path[0] === "variable"));
      if (!windows && !variables && !response.unknown_source) {
        if (compareError || !automatic) {
          toast(compareError || (noMcp ? "尚无同名 MCP，可在首次导出时生成" :
            response.mcp_pending ? "JSON 已保存 · MCP 待导出" : "未发现可同步的差异"), !!compareError);
        }
        return;
      }
      document.querySelector(".mcp-sync-modal")?.closest(".modal-mask").remove();
      const mask = document.createElement("div");
      mask.className = "modal-mask";
      const canImport = rows.some(row => row.can_import);
      const title = canImport ? "从 MCP 全量同步到 JSON" : noMcp ? "工程包含不支持的构件" : "MCP 与 JSON 差异";
      const intro = canImport ? '<p class="bulk-sync-intro">按现有工程MCP文件内容更新McgsStudio编辑器(JSON)中所选的内容。</p>' : "";
      const notices = [compareError, response.unknown_source ? "缺少可靠共同基线，无法确定部分差异的来源。可关闭并保留当前 JSON。" : ""].filter(Boolean);
      const notice = checkRows("warning", notices);
      mask.innerHTML = `<div class="modal-box mcp-sync-modal">
        <div class="mb-title">${title}</div>
        <div class="mb-body mcp-sync-list">${intro}${notice}${windows}${variables}</div>
        <div class="mb-actions"><button class="mb-cancel">关闭</button>
        <span class="sync-selection-warning" role="alert" hidden>请先勾选要同步的内容</span>
        <button class="mb-ok primary" ${canImport ? "" : "hidden"}>同步到 JSON</button></div></div>`;
      document.body.appendChild(mask);
      const close = () => mask.remove();
      const list = mask.querySelector(".mcp-sync-list");
      const selections = () => [...list.querySelectorAll("[data-sync-section]:checked")].map(item => item.dataset.syncSection);
      const button = mask.querySelector(".mb-ok");
      const hint=mask.querySelector(".sync-selection-warning");
      list.addEventListener("change", () => { hint.hidden=true; });
      mask.querySelector(".mb-cancel").onclick = close;
      button.onclick = async () => {
        const sections=selections();
        if(!sections.length){
          hint.hidden=false;
          list.querySelector("[data-sync-section]")?.focus();
          return;
        }
        button.disabled = true;
        if (await importMcpSections({...response.sync,openId}, sections)) close();
        else button.disabled = false;
      };
    } catch (error) {
      if (project) toast(error.message, true);
    }
  }



  function installBlurGuard(){
    if(window.__blurGuard) return;
    window.__blurGuard = true;
    document.addEventListener("mousedown", (e)=>{
      const ae = document.activeElement;
      if(!ae || !ae.blur) return;
      const inInspector = ae.closest && ae.closest("#inspector");
      const clickedInspector = e.target.closest && e.target.closest("#inspector");
      if(inInspector && !clickedInspector) ae.blur();      // 点面板外 → 先提交
    }, true);
  }

  function controlInspectorContext() {
    return {root:$("#inspector"), window:curWin, current:curCtl, render:renderInspector,
      getState:()=>ctlState, setState:state=>{ctlState=state;}};
  }
  document.addEventListener("click", event=>{
    if (!event.target.closest(".color-row")) $$("#inspector .pal-pop").forEach(pop=>pop.classList.add("hidden"));
    if (!event.target.closest(".lw-select")) $$("#inspector .lw-pop").forEach(pop=>pop.classList.add("hidden"));
  });
  function refreshPreviewFields(root,control){
    const hint=root.querySelector("[data-preview-hint]");
    if(!hint || !control) return;
    const field=root.querySelector('[data-prop="text"]');
    if(document.activeElement!==field) field.value=control.text??"";
    const isString=control.kind==="标签" ? outOf(control).type==="string"
      : varKindOf(project.variables.find(variable=>variable.name===control.inputVar)||{})===3;
    hint.hidden=!isString || !!control.text;
  }
  function bindInspector(c, context=controlInspectorContext()){
    const {root, window, current, render, getState, setState: setEditState} = context;
    const $ = selector => root.querySelector(selector);
    const $$ = selector => Array.from(root.querySelectorAll(selector));
    const write = context.write || ((path, value, immediate, receipt) => setProp(window, c.name, path, value, immediate, receipt));

    // 关键：commit 保存成功后会整树替换 project（project=fresh.spec），而属性面板刻意不重建
    //（防输入框失焦）。此时闭包里的 c 变成孤儿引用——后续"读-改-写"若基于它会用旧值覆盖新值
    //（实测：功能页先改动作 op 再改变量，变量写回把 op 覆盖回旧值）。
    // 因此一切交互 handler 必须 current() 现查最新控件对象，闭包 c 只作现查失败时的兜底。
    const cc=()=>current()||c;
    const hint=$("[data-preview-hint]");
    const sample=$('[data-prop="text"]');
    if(sample && hint){
      if(c.kind==="输入框" && c.password) sample.type="password";
      hint.refreshPreview=()=>refreshPreviewFields(root,cc());
      hint.refreshPreview();
      sample.onblur=()=>refreshPreviewFields(root,cc());
    }
    const unitVisible=$("[data-unit-visible]");
    const unitText=$("[data-unit-text]");
    if (unitVisible && !unitVisible.disabled) {
      unitVisible.onchange=async()=>{
        if(unitVisible.checked && cc().unitLabel &&
           !await confirmModal("已有独立单位标签，同时显示内置单位可能重复。仍要开启？")){
          unitVisible.checked=false;
          return;
        }
        await write("showUnit",unitVisible.checked,true);
      };
      unitText.onchange=()=>write("unit",unitText.value,true);
    }
    // 状态感知字段（内容/字色/填充）：有状态的控件按当前状态写回 up/down 或 states[i]
    const stateAware=(leaf,v)=>{
      const cur=cc();
      if(ctlStateCount(cur)<=0) return false;
      return applyStateField(cur,leaf,v,getState(),write);
    };
    // 标准按钮「相同属性/相同图片」：勾选瞬间以 S0(抬起)为权威，把 S0 复制到 S1；
    // 用一次 commit 写两态（避免两次 setProp 触发 revision 抖动）。取消勾选只改标志，保留当前两态值。
    const BTN_STATE_FIELDS=["text","color","fill","border","fontSize","align","valign"];  // 工程JSON字段是 color（不是 text_color，ctlStateOf/applyStateField 均用 color）
    const syncFromUp=(kindFlag)=>{
      const cur=cc(); if(!cur || cur.kind!=="标准按钮") return;
      const up={...(cur.up||{})}, down={...(cur.down||{})};
      if(kindFlag==="sameProps"){
        // S1 同步 S0 的全部基础属性（图片不在其中，由 sameImage 管）
        const src={...up}; delete src.image;
        Object.keys(down).forEach(k=>{ if(!(k in src)) delete down[k]; });
        BTN_STATE_FIELDS.forEach(k=>{ if(k in src) down[k]=src[k]; else delete down[k]; });
      }
      const patch={[kindFlag]:true};
      if(kindFlag==="sameProps") patch.down=down;
      if(kindFlag==="sameImage") patch.down={...down, image: up.image??null};
      // 多字段原子写：逐路径 setProp（同一 tick，commit 内部串行 + 防抖）
      Object.keys(patch).forEach(k=>write(k,patch[k]));
    };
    $$("[data-prop]").forEach(el=>{
      const digitDefault=["标签","输入框"].includes(cc()?.kind)
        ? ({maxSignificantDigits:0,minIntegerDigits:1,decimals:2})[el.dataset.prop] : null;
      const handler=()=>{
      const path=el.dataset.prop;
      // 输入框"变量"是填入式（2026-11-21 设计要求）：按名查变量表联动数据格式（浮点→浮点格式，整数→进制），
      // 并重建面板切换可用字段。只在失焦/回车（change）时联动，避免逐字符重建打断输入。
      if(path==="inputVar"){
        const nm=(el.value||"").trim();
        if(!checkBoundVariable(el,nm,scalarVariables))return;
        write("inputVar",nm||null);
        const v=(project.variables||[]).find(x=>x.name===nm);
        const k=varKindOf(v);
        const cf=+((cc().numberFormat)??0);
        if(k===2 && cf!==3){
          write("numberFormat",3);
          if(cc().maxSignificantDigits==null && cc().minIntegerDigits==null){
            write("naturalDecimal",true);
            write("maxSignificantDigits",0);
            write("minIntegerDigits",1);
            write("decimals",2);
          }
        }
        if(k!==2 && cf===3) write("numberFormat",0);
        renderCanvas(); render();
        return;
      }
      if(path==="alarmObject"&&!checkBoundVariable(el,el.value.trim(),alarmVariables))return;
      const expression=["enabledExpression","visibility.expression","expression"].includes(path)&&el.tagName==="INPUT";
      if(expression){
        const raw=el.value.trim();
        if(extractVarNames(raw).includes(raw)){
          const allowed=path==="expression"&&outOf(cc()).type==="string"?["字符串"]:numericVariables;
          if(!checkBoundVariable(el,raw,allowed))return;
        }
      }
      // 相同属性/相同图片：勾选=S0 同步 S1 + 写标志；取消=只写标志 false
      if(path==="sameProps" || path==="sameImage"){
        const on=!!el.checked;
        const cur=cc();
        if(on && cur && cur.kind==="标准按钮") syncFromUp(path);
        else write(path,on);
        render(); renderCanvas();
        return;
      }
      let v=el.type==="checkbox"?el.checked:el.value;
      if(path==="alarmObject")v=v.trim();
      if(el.type==="number") v=+v;
      if(digitDefault!=null && el.value==="") return;
      if(digitDefault!=null && !el.validity.valid){
        el.reportValidity();
        return;
      }
      // radio/select 里这些 path 是数值语义，必须转 int（否则工程JSON存成字符串，渲染严格比较失效）
      if(["align","valign","borderType","visibility.mode","numberFormat","decimals","minIntegerDigits","enabledWhen","disabledStyle"].includes(path)) v=+v;
      if(["text","color","fill","fontSize","fontFamily","bold","align","valign","border"].includes(path)){
        if(stateAware(path,v)){ renderCanvas(); return; }
      }
      // 可见度 mode 常态可选：勾选式构件未勾选时不写工程JSON（避免凭空造 visibility）；
      // 动画显示/百分比填充常驻模式无勾选框，允许直接写 mode（表达式为空时 converter 不写入文件）。
      if(path==="visibility.mode" && !(cc().visibility) && !["动画显示","百分比填充","报警条"].includes(cc().kind)){ renderCanvas(); return; }
      if(path.startsWith("rect.")||path.startsWith("radius.")){
        const cur=cc();
        const base=path.split(".")[0];
        const dflt=base==="radius"?[0,0]:[0,0,100,60];   // radius 只有 x/y，别混入 rect 的缺省（曾产生 [5,0,100,60] 脏数据）
        const arr=[...(cur[base]||dflt)]; arr[+path.split(".")[1]]=v;
        if(base==="radius" && +path.split(".")[1]===0) arr[1]=v;   // 圆角 x/y 同步（MCGS 拖动语义：一个值控制两侧）
        write(base,arr);
      } else if(path.includes(".")){
        const cur=cc();
        const [a,b]=path.split("."); const obj={...(cur[a]||{})}; obj[b]=v; write(a,obj);
      } else write(path,v);
      // 表达式字段：引用了未定义变量 → 提示「未知对象 是否添加变量」（2026-11-22 设计要求）
      if(expression)checkUnknownOnInput(el,el.value);
      renderCanvas();
      // 联动字段：改了要让面板重新渲染出对应子字段（这些不是高频输入，重建不碍事）
      if(path==="outputType" && v==="number") ensureLabelNumericDefaults(cc(), write);
      if(path==="outputType"||path==="showOutput") render();
      // 显示输出表达式：就地更新类型匹配提示，不重建面板（否则每次输入都丢光标，输入困难）
      if(path==="expression" && cc().kind==="标签"){
        const _o = outOf(cc());
        refreshOutputTypeHint(el, _o.type);
      }
      if(path==="numberFormat" && cc().kind==="标签" && (cc().minIntegerDigits??1)>(v===1?8:v===2?32:16)){
        write("minIntegerDigits",1);
      }
      if(path==="naturalDecimal" && !v) {
        if(["标签","输入框"].includes(cc().kind)) write("maxSignificantDigits",0);
        write("roundHalf",true);
      }
      if(path==="naturalDecimal"||path==="numberFormat") render();   // 输入框格式联动（自然小数→固定位数可编辑）
      };
      // change 一定会触发（失焦/回车）；文本与数字再加 input 实时生效（commit 内部 250ms 防抖）
      el.onchange = handler;
      if(digitDefault!=null){
        el.onblur=()=>{ if(!el.validity.valid || el.value==="") el.value=cc()?.[el.dataset.prop]??digitDefault; };
      }
      if(el.tagName==="INPUT" && (el.type==="text" || el.type==="number") && !["inputVar","alarmObject"].includes(el.dataset.prop)){   // inputVar 只在 change 联动（避免逐字符重建成失焦）
        el.oninput = ()=>{ if(!el.dataset.composing) handler(); };
        el.oncompositionstart = ()=>{ el.dataset.composing="1"; };
        el.oncompositionend = ()=>{ delete el.dataset.composing; handler(); };
      }
    });
    // ---- 自定义色板交互 ----
    // 提交入口（状态感知）：更新工程JSON+画布+局部更新色块/hex 显示，不重建面板（保住打开的色板）
    // 提交入口（状态感知）：统一把颜色规范成 [r,g,b]（工程JSON颜色一律数组；整数只用于 native 写入文件）
    const toRgbArr=(v)=>{
      if(v===null||v===undefined) return null;
      if(Array.isArray(v)) return v;
      if(typeof v==="number") return [(v>>16)&255,(v>>8)&255,v&255];
      return null;
    };
    const arrToHex=(v)=>v?"#"+v.map(x=>x.toString(16).padStart(2,"0")).join(""):"";
    const applyColor=(key,vRaw)=>{
      const v=toRgbArr(vRaw);
      if((key==="color"||key==="fill"||key==="border") && stateAware(key,v)){ }
      else write(key,v);
      renderCanvas();
      const row=$(`.color-row[data-ck="${key}"]`);
      if(row){
        const sw=row.querySelector(".swatch-btn");
        if(sw) sw.style.background=v?arrToHex(v):EMPTY_SWATCH;   // 清空后显示斜线空态
        const tx=row.querySelector("[data-colortxt]"); if(tx) tx.value=arrToHex(v);
      }
    };
    const closePal=(key)=>{
      const pop=$(`.pal-pop[data-pop="${key}"]`);
      if(pop) pop.classList.add("hidden");
    };
    // 打开/关闭色板（同一时间只开一个）
    $$("[data-swatch]").forEach(el=>el.onclick=(e)=>{
      e.stopPropagation();
      const key=el.dataset.swatch;
      $$(".pal-pop").forEach(p=>{ if(p.dataset.pop!==key) p.classList.add("hidden"); });
      const pop=$(`.pal-pop[data-pop="${key}"]`);
      if(pop) pop.classList.toggle("hidden");
    });
    // 常用色：点击立即生效并关闭（key 必须取所在 color-row 的字段名，不能取色值）
    $$("[data-pal-c]").forEach(el=>el.onclick=()=>{
      const key=el.closest(".color-row")?.dataset.ck;
      if(!key) return;
      applyColor(key, parseInt(el.dataset.palC.slice(1),16));
      closePal(key);
    });
    // 拾色器：拖动仅预览（更新按钮色/hex），确认才提交
    $$("[data-pick]").forEach(el=>{
      el.oninput=()=>{
        const key=el.dataset.pick; const v=parseInt(el.value.slice(1),16);
        const row=el.closest(".color-row");
        const sw=row?.querySelector(".swatch-btn"); if(sw) sw.style.background=el.value;
        const tx=row?.querySelector("[data-colortxt]"); if(tx) tx.value=el.value;
        void key; void v;
      };
    });
    $$("[data-ok]").forEach(el=>el.onclick=()=>{
      const key=el.dataset.ok;
      const pop=$(`.pal-pop[data-pop="${key}"]`);
      const pick=pop?.querySelector(".pal-pick");
      if(pick) applyColor(key,parseInt(pick.value.slice(1),16));
      closePal(key);
    });
    $$("[data-cancel]").forEach(el=>el.onclick=()=>{
      const key=el.dataset.cancel; closePal(key);
    });
    // 点空白关闭所有色板
    // hex 手输（回车/失焦提交）
    $$("[data-colortxt]").forEach(el=>el.onchange=()=>{
      const key=el.dataset.colortxt;
      if(!el.value.trim()){ applyColor(key,null); return; }   // 清空=清除颜色
      const v=parseHex(el.value);
      if(v===null) return;
      applyColor(key,v);
    });
    $$("[data-colorclr]").forEach(el=>el.onclick=()=>{
      const key=el.dataset.colorclr;
      applyColor(key,null); closePal(key);
    });
    // ---- 线宽下拉 ----
    $$("[data-lwsel]").forEach(el=>{
      const btn=el.querySelector(".lw-btn"), pop=el.querySelector(".lw-pop");
      btn.onclick=(e)=>{ e.stopPropagation(); pop.classList.toggle("hidden"); };
      pop.querySelectorAll("[data-lw]").forEach(it=>it.onclick=()=>{
        const w=+it.dataset.lw;
        write("borderWidth",w);
        const btnLine=btn.querySelector(".lw-line"); if(btnLine) btnLine.style.height=w+"px";
        const btnN=btn.querySelector(".lw-n"); if(btnN) btnN.textContent=w;
        pop.classList.add("hidden");
      });
    });
    // 组合框两栏背景图（2026-11-23 设计要求：显示栏/下拉框，工程JSON comboImages={show,drop}）
    const setComboImg=(side,name)=>{
      const cur=current()||{};
      const ci={...(cur.comboImages||{})};
      if(name) ci[side]=name; else delete ci[side];
      write("comboImages",Object.keys(ci).length?ci:null);
      renderCanvas(); render();
    };
    $$("[data-cimg-pick]").forEach(el=>el.onchange=()=>{
      setComboImg(el.dataset.cimgPick, el.value||null);
    });
    $$("[data-cimg-clear]").forEach(el=>el.onclick=()=>{
      setComboImg(el.dataset.cimgClear, null);
    });
    $$("[data-cimg-upload]").forEach(el=>el.onclick=()=>{
      const side=el.dataset.cimgUpload;
      const inp=document.createElement("input");
      inp.type="file"; inp.accept="image/png,image/jpeg,image/bmp,image/webp";
      inp.onchange=async()=>{
        const f=inp.files&&inp.files[0]; if(!f) return;
        if(f.size>5*1024*1024){ toast("图片超过 5MB，请先压缩",true); return; }
        el.disabled=true;
        try{
          const b64=await new Promise((res,rej)=>{
            const fr=new FileReader();
            fr.onload=()=>res(String(fr.result));
            fr.onerror=()=>rej(new Error("读取文件失败"));
            fr.readAsDataURL(f);
          });
          const r=await api("/api/upload_image",{
            window, control:c.name, ...context.memberRequest, state:stateIndex,
            file_b64:b64, orig_name:f.name, mode:"stretch"
          });
          if(!r.ok) throw new Error(r.error||"上传失败");
          setComboImg(side, r.file);
          await loadAssets();
          toast("已加入素材："+r.file);
        }catch(e){ toast(e.message,true); }
        finally{ el.disabled=false; }
      };
      inp.click();
    });
    // 属性面板内的状态切换（与画布工具栏、状态页联动）
    // 标准按钮动作参数（2026-11-21 多选版）：三个勾选独立写 openWindow/closeWindow/dataAction
    const setWinAct = (key, val) => {
      write(key, val);
      renderCanvas();
      render();
    };
    // 抬起动作（2026-11-21 设计要求）：读写 actions 数组
    const getActs = () => { const cc2 = current() || {}; return JSON.parse(JSON.stringify(cc2.actions || [])); };
    const setActs = (arr) => write("actions", arr);
    const raRebuild = () => { const cc2 = current() || {}; return (cc2.actions || []).slice(); };
    const RA_DATA = ["set1", "set0", "invert", "press_release_1_0", "press_release_0_1"];
    $$("[data-ra-chk]").forEach(el => el.onchange = () => {
      const t = el.dataset.raChk;
      let acts = raRebuild();
      if (t === "data") {
        // 数据对象值操作：勾选/取消都先删干净全部 data 类动作（防残留堆积，2026-11-21 修）
        acts = acts.filter(a => !RA_DATA.includes(a.action));
      } else {
        acts = acts.filter(a => a.action !== t);
      }
      if (el.checked) {
        if (t === "openWindow" || t === "closeWindow") {
          const w0 = (project.windows || [])[0];
          acts.push({ action: t, target: w0 ? w0.name : "" });
        } else {
          acts.push({ action: "set1", target: "", bit: null, constant: null });
        }
      }
      setActs(acts); render();
    });
    $$("[data-ra-win]").forEach(el => el.onchange = () => {
      const t = el.dataset.raWin;
      const acts = raRebuild(); const a = acts.find(x => x.action === t);
      if (a) { a.target = el.value; setActs(acts); }
    });
    $$("[data-ra-var]").forEach(el => el.onchange = () => {
      const raw=el.value.trim();
      const acts=raRebuild();
      const action=acts.find(x=>["set1","set0","invert","press_release_1_0","press_release_0_1"].includes(x.action));
      if(!action||!checkBoundVariable(el,raw,action.bit!=null?["整数"]:numericVariables))return;
      if(action.target!==raw)delete action.target_id;
      action.target=raw;
      setActs(acts);
    });
    $$("[data-ra-op]").forEach(el => el.onchange = () => {
      const acts = raRebuild(); const a = acts.find(x => ["set1","set0","invert","press_release_1_0","press_release_0_1"].includes(x.action));
      if (a) { a.action = el.value; setActs(acts); }
    });
    $$("[data-ra-bitop]").forEach(el => el.onchange = () => {
      const acts = raRebuild(); const a = acts.find(x => ["set1","set0","invert","press_release_1_0","press_release_0_1"].includes(x.action));
      if(a){
        const bound=project.variables.find(variable=>variable.name===a.target);
        if(el.checked&&bound&&varKindOf(bound)!==1){el.checked=false;toast("接位操作需要整数变量",true);return;}
        a.bit=el.checked?0:null;setActs(acts);render();
      }
    });
    $$("[data-ra-bit]").forEach(el => el.onchange = () => {
      // 原生接位动作以 0–31 位号编码。
      const acts = raRebuild(); const a = acts.find(x => ["set1","set0","invert","press_release_1_0","press_release_0_1"].includes(x.action));
      if (!a) return;
      const t = el.value.trim();
      if(!/^\d+$/.test(t)||+t>31){markVarInvalid(el,"指定位须为 0–31 的整数");return;}
      clearVarInvalid(el);
      a.bit=+t;
      delete a.bit_id;
      setActs(acts);
    });
    // 分段状态（2026-11-22 设计要求）：状态名/分段值/增/删 → states[]
    $$("[data-st-value]").forEach(el => el.onchange = () => {
      const control = current();
      if (!control || el.value === "") { render(); return; }
      try {
        const previousIndex = +el.dataset.stValue;
        const value = Number(el.value);
        const next = editSegmentValue(control.states || [], previousIndex, value);
        const receipt = previousIndex === next.index
          ? `已更新第 ${next.index + 1} 段，分段点 ${value}`
          : `原第 ${previousIndex + 1} 段已移到第 ${next.index + 1} 段，分段点 ${value}`;
        write("states", next.states, false, receipt);
        setEditState(next.index);
      } catch (error) {
        toast(error.message, true);
      }
      render(); renderCanvas();
    });
    $$("[data-st-del]").forEach(el => el.onclick = () => {
      const i = +el.dataset.stDel; const cc2 = current(); if (!cc2) return;
      const arr = JSON.parse(JSON.stringify(cc2.states || []));
      if (arr.length <= 1 || isBitDisplay(cc2) && arr.length <= 2) return;
      arr.forEach((state, index) => { state.value ??= index; });
      const [removed] = arr.splice(i, 1);
      write("states", arr, false,
        `已删除第 ${i + 1} 段，分段点 ${removed.value}`);
      if (i < getState() || getState() >= arr.length) setEditState(getState()-1);
      render(); renderCanvas();
    });
    $$("[data-st-add]").forEach(el => el.onclick = () => {
      const cc2 = current(); if (!cc2) return;
      const arr = JSON.parse(JSON.stringify(cc2.states || []));
      if (arr.length >= 50 || isBitDisplay(cc2) && arr.length >= 2) return;
      const last = arr.length ? (arr[arr.length - 1].value ?? (arr.length - 1)) : -1;
      if (!Number.isFinite(Math.fround(last + 1)) || Math.fround(last + 1) <= Math.fround(last)) {
        toast("分段点超出可新增的浮点数范围", true); return;
      }
      arr.push({ name: "", value: last + 1, text: "", color: null, fill: null, image: null });
      write("states", arr, false,
        `已新增第 ${arr.length} 段，分段点 ${last + 1}`);
      setEditState(arr.length-1);
      render(); renderCanvas();
    });
    $$("[data-st-sel]").forEach(el => el.onclick = () => {
      // 只切参数编辑目标，不重绘画布——画布全局状态由窗口状态栏独占
      setEditState(+el.dataset.stSel);
      render();
    });
    $$("[data-cstate]").forEach(el=>el.onclick=()=>{ setEditState(+el.dataset.cstate); render(); });   // 控件级状态（只影响本面板编辑目标）
    $$("[data-gstate]").forEach(el=>el.onclick=()=>setState(+el.dataset.gstate));
    $$(".state-item").forEach(el=>el.onclick=()=>setState(+el.dataset.state));
    $$("[data-del-ctl]").forEach(el=>el.onclick=()=>deleteControl());
    $$(".ov-item").forEach(el=>el.onclick=()=>selectCtl(el.dataset.pick));
    // 标准按钮图片双槽：S0→image / S1→down.image（共用入口按当前高亮状态调用）
    // 勾「相同图片」时两态联动：改任一态，另一态写同图。
    const setSlotImg = (key, file) => {
      const cur = cc();
      const linked = !!(cur && cur.sameImage);
      if (key === "up") {
        write("image", file);
        if (linked) {
          const down = Object.assign({}, cur.down||{}, file!==null?{image:file}:{});
          if (file===null) delete down.image;
          write("down", Object.keys(down).length?down:null);
        }
      } else {
        const down = Object.assign({}, cur.down || {}, file!==null?{image:file}:{});
        if (file === null) delete down.image;
        write("down", Object.keys(down).length ? down : null);
        if (linked) write("image", file);
      }
      renderCanvas(); render();
    };
    // 共用图片入口写入：按构件类型落到当前高亮状态的正确字段
    const writeImageToState = (file) => {
      const cur = cc(); if(!cur) return;
      if (cur.kind === "标准按钮") { setSlotImg(getState()===0?"up":"down", file); return; }
      if(!applyStateField(cur,"image",file,getState(),write)) write("image",file);
      renderCanvas(); render();
    };
    // 图片组：下拉选素材（写回当前状态），清除按钮
    $$("[data-image-pick]").forEach(el=>el.onchange=()=>{
      const v=String(el.value||"").trim();
      if(!v) return;                       // 占位项"（从已有素材选择）"不写
      writeImageToState(v);
    });
    $$("[data-imgslot]").forEach(el => el.onclick = (e) => {
      if (e.target.closest("select,button")) return;
      setEditState(+el.dataset.imgslot);
      render();
    });
    // 选择本地图片：用户零规则——不改名不压尺寸，后端按控件 rect 适配成规整 PNG
    $$("[data-image-upload]").forEach(el=>el.onclick=()=>{
      const inp=document.createElement("input");
      inp.type="file"; inp.accept="image/png,image/jpeg,image/bmp,image/webp";
      inp.onchange=async()=>{
        const f=inp.files&&inp.files[0]; if(!f) return;
        if(f.size>5*1024*1024){ toast("图片超过 5MB，请先压缩",true); return; }
        const btn=el; const oldTxt=btn.textContent;
        btn.disabled=true; btn.textContent="处理中…";
        try{
          const b64=await new Promise((res,rej)=>{
            const fr=new FileReader();
            fr.onload=()=>res(String(fr.result));
            fr.onerror=()=>rej(new Error("读取文件失败"));
            fr.readAsDataURL(f);
          });
          const r=await api("/api/upload_image",{
            window, control:c.name, ...context.memberRequest, state:stateIndex,
            file_b64:b64, orig_name:f.name, mode:"stretch"   // MCGS 显示是缩放到控件区域（拉伸铺满）
          });
          if(!r.ok) throw new Error(r.error||"上传失败");
          writeImageToState(r.file);
          await loadAssets();
          toast("已加入素材："+r.file);
        }catch(e){ toast(e.message,true); }
        finally{ btn.disabled=false; btn.textContent=oldTxt; }
      };
      inp.click();
    });
    $$("[data-image-clear]").forEach(el=>el.onclick=()=>{
      writeImageToState(null);
    });

  }

  // ---------- 操作 ----------
  // Generated from assets/defaults/editor_defaults.json; do not edit this block manually.
  // BEGIN GENERATED EDITOR DEFAULTS
  const DEFAULT_PARAMS = {"位图":{"rect":[20,20,100,60],"image":"@sys:位图_新建默认图片.png"},"动画按钮":{"rect":[233,283,100,60],"fill":null,"fontSize":14,"fontFamily":"宋体","bold":true,"text":"OFF","states":[{"text":"OFF","image":"@sys:动画按钮_默认图片.png","fill":null,"fontFamily":"宋体","bold":true},{"text":"ON","image":"@sys:动画按钮_默认图片_1.png","fill":null,"fontFamily":"宋体","bold":true}]},"动画显示":{"rect":[402,283,60,60],"fill":null,"fontSize":14,"fontFamily":"宋体","bold":true,"states":[{"text":"","image":"@sys:动画显示_默认图片.png","fill":null,"fontFamily":"宋体","bold":true},{"text":"","image":"@sys:动画显示_默认图片_1.png","fill":null,"fontFamily":"宋体","bold":true}]},"圆角矩形":{"rect":[233,32,100,60],"fill":null,"border":[0,0,0],"borderWidth":2,"radius":[10,10]},"存盘浏览":{"rect":[0,0,397,217]},"报警条":{"rect":[0,0,252,60],"fill":null,"border":null,"alarmObject":"","fontSize":14,"fontFamily":"宋体","bold":true},"报警浏览":{"rect":[0,0,397,217]},"标准按钮":{"rect":[84,281,100,60],"fill":null,"border":null,"borderWidth":1,"fontSize":14,"fontFamily":"宋体","bold":true,"text":"抬起","image":"@sys:标准按钮_默认图片.png","down":{"text":"按下","image":null,"fontFamily":"宋体","bold":true},"sameProps":false,"sameImage":false,"pressScript":"","releaseScript":"","up":{"fontFamily":"宋体","bold":true}},"标签":{"rect":[84,160,100,60],"fill":[255,255,255],"border":[0,0,0],"borderWidth":2,"fontSize":14,"fontFamily":"宋体","bold":true,"numberFormat":3,"naturalDecimal":true,"minIntegerDigits":1,"maxSignificantDigits":0,"decimals":2},"椭圆":{"rect":[382,32,100,60],"fill":null,"border":[0,0,0],"borderWidth":2},"百分比填充":{"rect":[554,157,100,60],"fill":[128,128,128],"bg":[255,255,255],"color":[0,0,0],"fontSize":14,"borderType":2,"bold":true,"fontFamily":"宋体"},"直线":{"rect":[531,57,144,0],"fill":null,"border":[0,0,0],"borderWidth":2},"矩形":{"rect":[84,32,100,60],"fill":null,"border":[0,0,0],"borderWidth":2},"组合框":{"rect":[524,291,160,157],"fill":null,"border":null,"borderWidth":1,"bold":true,"fontSize":14,"rowHeight":35,"textColor":[0,0,0],"oddBg":[255,255,255],"evenBg":[255,255,255],"comboImages":null,"fontFamily":"宋体"},"输入框":{"rect":[382,159,100,60],"fill":[255,255,255],"borderWidth":1,"fontSize":14,"borderType":2,"align":1,"valign":1,"text":"","fontFamily":"宋体","bold":true,"minValue":-10000000,"maxValue":10000000,"numberFormat":0,"decimals":2,"naturalDecimal":true,"maxSignificantDigits":0,"minIntegerDigits":1,"roundHalf":true,"enabledExpression":"","enabledWhen":0,"disabledStyle":0}};
  // END GENERATED EDITOR DEFAULTS
  // Prefer a 24-pixel diagonal cascade; wrap within the window and avoid occupied origins.
  function creationRect(size,bounds,controls,origin){
    const [width,height]=size;
    const maxX=Math.max(0,bounds[0]-width),maxY=Math.max(0,bounds[1]-height);
    const baseX=Math.min(maxX,Math.max(0,origin[0])),baseY=Math.min(maxY,Math.max(0,origin[1]));
    const occupied=new Set(controls.filter(c=>Array.isArray(c.rect)).map(c=>c.rect[0]+","+c.rect[1]));
    const free=(x,y)=>!occupied.has(x+","+y);
    for(let step=0;step<=controls.length;step++){
      const x=baseX+step*24,y=baseY+step*24;
      if(x>maxX || y>maxY) break;
      if(free(x,y)) return [x,y,width,height];
    }
    for(let y=0;y<=maxY;y+=24) for(let x=0;x<=maxX;x+=24){
      if(free(x,y)) return [x,y,width,height];
    }
    // A dense layout can occupy every grid point; use remaining integer coordinates.
    for(let y=0;y<=maxY;y++) for(let x=0;x<=maxX;x++){
      if(free(x,y)) return [x,y,width,height];
    }
    return [baseX,baseY,width,height];
  }

  async function addControl(kind){
    // 默认参数可能还没加载完（异步），这里兜底等一次
    if(!(COMP_DEFAULTS.kinds && Object.keys(COMP_DEFAULTS.kinds).length)) await loadDefaults();
    const w=curWindowObj(); if(!w) return;
    let n=0; while(w.controls.some(c=>c.name===kind+"_"+n)) n++;
    const name=kind+"_"+n;
    const info=(COMP_DEFAULTS.kinds||{})[kind]||{};      // 来自 800×480 默认参数程序
    const def=info.defaults||{};
    // 新建尺寸优先使用共享编辑策略，原生模板作为未定义构件的回退。
    const policyRect=(DEFAULT_PARAMS[kind]||{}).rect;
    const size=policyRect?policyRect.slice(2):info.size || (def.rect?def.rect.slice(2):[100,60]);
    const bounds=w.size || project.project?.resolution || [1024,600];
    const origin=kind==="位图"?[20,20]:[Math.round((bounds[0]-size[0])/2),Math.round((bounds[1]-size[1])/2)];
    const obj={name,kind,rect:creationRect(size,bounds,w.controls,origin),z:w.controls.length};
    // 全字段默认：填充/边线/字色/线宽/字号/字体/加粗/对齐/圆角/文本/状态
    if(Array.isArray(def.fill)) obj.fill=[...def.fill];
    if(Array.isArray(def.border)) obj.border=[...def.border];
    if(isSymbol(kind)) Object.assign(obj,{fill:[192,192,192],border:[0,0,0],borderWidth:1,
      direction:kind==="箭头"?"right":"up", ...(kind==="三角形"?{tipPercent:50}:{})});
    if(Array.isArray(def.color)) obj.color=[...def.color];
    if(def.borderWidth!=null) obj.borderWidth=def.borderWidth;
    if(def.borderType!=null) obj.borderType=def.borderType;
    else if((DEFAULT_PARAMS[kind]||{}).borderType!=null) obj.borderType=DEFAULT_PARAMS[kind].borderType;   // 输入框边界类型兜底
    if(def.fontSize) obj.fontSize=def.fontSize;
    else if((DEFAULT_PARAMS[kind]||{}).fontSize) obj.fontSize=DEFAULT_PARAMS[kind].fontSize;   // 字号兜底（server defaults 缺项时）
    if(def.fontFamily) obj.fontFamily=def.fontFamily;
    // 2026-11-24 设计要求：**有文本的构件字体只支持宋体、文本默认加粗**——通用规则，新建即生效
    // （不是只改一次）。无文本构件（矩形/位图/报警浏览/存盘浏览…）不写字体/加粗字段，避免污染工程JSON。
    if(TEXT_KINDS.includes(kind)){
      obj.fontFamily="宋体";
      obj.bold=true;
    }
    if(def.align!=null) obj.align=def.align;
    if(def.valign!=null) obj.valign=def.valign;
    if(Array.isArray(def.radius)) obj.radius=[...def.radius];
    if(kind==="圆角矩形") obj.radius=[10,10];   // 设计要求规则：手动新建圆角默认 10（AI 规划布局时才由 AI 按尺寸/角色自适应）
    else if(Array.isArray((DEFAULT_PARAMS[kind]||{}).radius)) obj.radius=[...(DEFAULT_PARAMS[kind].radius)];   // 服务器默认缺项时用前端内置兜底（如旧实例缓存无 radius）
    // 通用补默认：内置表里 obj 尚未具备的字段一律补上（覆盖内容/字色/操作属性/安全属性等新增字段）
    {
      const fb = DEFAULT_PARAMS[kind] || {};
      for (const [k, v] of Object.entries(fb)) {
        if (k === "rect" || (k in obj)) continue;
        obj[k] = Array.isArray(v) ? [...v] : v;
      }
    }
    if(def.text!=null && def.text!=="") obj.text=def.text;
    else if((DEFAULT_PARAMS[kind]||{}).text) obj.text=DEFAULT_PARAMS[kind].text;   // 文本兜底（如输入框默认"输入框"）
    if(Array.isArray(def.states)&&def.states.length) obj.states=def.states.map(s=>({...s}));
    // 只有复杂构件才需要模板克隆（其余走 native 模块参数化新建，标了反而语义混乱）
    if(["组合框","实时曲线","历史曲线","存盘浏览","报警条","配方","报警浏览"].includes(kind)) obj.template=true;
    if(["动画按钮","动画显示"].includes(kind)) {
      [obj,...(obj.states||[])].forEach(o=>{delete o.border;delete o.borderWidth;delete o.line_width;});
    }
    if(kind==="报警条"){delete obj.borderWidth;delete obj.line_width;}
    for(const [key,value] of Object.entries(DEFAULT_PARAMS[kind]||{})){
      if(key!=="rect") obj[key]=JSON.parse(JSON.stringify(value));
    }
    if(kind==="位图"){
      for(const key of ["fill","border","borderWidth","color","fontSize","fontFamily","bold","align","valign"]) delete obj[key];
    }
    if(["实时曲线","历史曲线","报警浏览","存盘浏览","配方"].includes(kind)){
      for(const key of Object.keys(obj)) if(!["name","kind","rect","z","template"].includes(key)) delete obj[key];
    }
    const windowName = curWin;
    curWindowObj().controls.push(obj);
    setSelection([name]);
    collapsed.delete(windowName);
    selWin = windowName;
    renderAll();
    commit({op:"add_control",window:windowName,control_obj:obj},true).then(ok => {
      if (!ok || curWin !== windowName) return;
      const el = $$(".tree-ctl").find(item => item.dataset.win === windowName && item.dataset.ctl === name);
      if(el) el.scrollIntoView({block:"nearest"});
      toast("已新建："+name);
    });
  }
  function deleteControl(){
    const names = new Set(selectionControls().map(c => c.name));
    if (!names.size) { toast("先选中要删除的构件",true); return; }
    const window = curWindowObj();
    window.controls = window.controls.filter(c => !names.has(c.name));
    setSelection();
    commit({op:"batch",operations:[...names].map(control => ({op:"del_control",window:curWin,control}))},true);
    renderInspector(); renderCanvas(); renderTree();
  }

  function hexToRgb(h){ // "#rrggbb"→[r,g,b]；null/undefined→null
    if(!h) return null;
    const m=/^#([0-9a-f]{6})$/i.exec(String(h).trim());
    if(!m) return null;
    const n=parseInt(m[1],16);
    return [(n>>16)&255,(n>>8)&255,n&255];
  }

  // ---------- 事件 ----------
  $("#win-select") && ($("#win-select").onchange=()=>{});
  $("#canvas-wrap").onscroll=syncRulerScroll;
  $("#ruler-corner").onclick=()=>{ const w=$("#canvas-wrap"); w.scrollLeft=0; w.scrollTop=0; syncRulerScroll(); toast("已对齐到左上角"); };
  $("#state-prev").onclick=()=>setState(stateIndex-1);
  $("#state-next").onclick=()=>setState(stateIndex+1);
  $("#condition-preview").onclick=openConditionPreview;
  $$("#inspector .tab").forEach(button=>button.onclick=()=>{
    if(selected) tab=button.dataset.tab;
    else winTab=button.dataset.tab;
    renderInspector();
  });
  $("#zoom").oninput=e=>{ zoom=+e.target.value/100; $("#zoom-val").textContent=e.target.value+"%"; renderCanvas(); };
  let historyBusy = false;
  const historyQueue = [];
  async function editHistory(direction) {
    if (!project || dragging) return;
    historyQueue.push({direction, projectId:openedProjectId});
    if (historyBusy) return;
    historyBusy = true;
    try {
      while (patchQueue.length || sending) if (!(await flushPatches())) { historyQueue.length = 0; return; }
      while (historyQueue.length) {
        const next = historyQueue.shift();
        if (next.projectId !== openedProjectId) continue;
        try {
          const result = await api(`/api/${next.direction}`, {expect_revision:revision,expect_open_id:next.projectId});
          revision = result.revision;
          await refresh(true);
          toast(next.direction === "undo" ? "已撤销" : "已重做");
        } catch (error) { toast(error.message,true); }
      }
    } finally { historyBusy = false; }
  }
  $("#btn-undo").onclick=()=>editHistory("undo");
  $("#btn-redo").onclick=()=>editHistory("redo");
  $("#btn-cut").onclick=()=>copySelection(true);
  $("#btn-copy").onclick=()=>copySelection(false);
  $("#btn-group").onclick=()=>changeEditorGroup("merge_editor_group");
  $("#btn-ungroup").onclick=()=>selectedEditorGroup()
    ? changeEditorGroup("ungroup_editor_group") : splitSelectedNativeGroup();
  $("#btn-paste").onclick=pasteSelection;
  $("#btn-delete-control").onclick=deleteControl;
  $("#btn-select-tool").onclick=()=>$("#canvas-wrap").focus();
  $("#insert-menu").innerHTML=PALETTE.map(([kind,id,unavailable])=>
    `<button type="button" data-insert-kind="${kind}"${unavailable?` disabled aria-label="${kind}（${unavailable}）"`:""}>${paletteIcon(id)}${kind}</button>`).join("");
  $("#palette").onclick=event=>{
    const button=event.target.closest("button[data-kind]");
    if(button && !button.disabled) addControl(button.dataset.kind);
  };
  const layoutGroups=new Map($$("[data-layout-group]").map(group=>[group.dataset.layoutGroup,group]));
  const layoutSubmenu=(label,actions)=>
    `<details class="layout-submenu" data-submenu><summary>${label}</summary><div class="layout-submenu-options">${actions}</div></details>`;
  $("#layout-menu").innerHTML=["叠放次序","对齐","均匀分布","统一尺寸","组合"].map(label=>
    layoutSubmenu(label,Array.from(layoutGroups.get(label).querySelectorAll("button"),button=>{
      const name=button.getAttribute("aria-label");
      const shortcut=button.title.slice(name.length).trim();
      const action=button.dataset.canvasCommand
        ? `data-layout-action="${button.dataset.canvasCommand}"` : `data-trigger="${button.id}"`;
      return `<button type="button" ${action}>${button.querySelector("svg").outerHTML}${name}${shortcut?`<kbd>${shortcut}</kbd>`:""}</button>`;
    }).join(""))).join("") +
    layoutSubmenu("翻转（符号）", `<button type="button" data-symbol-action="flip-horizontal">水平翻转</button><button type="button" data-symbol-action="flip-vertical">垂直翻转</button>`) +
    layoutSubmenu("旋转（符号）", `<button type="button" data-symbol-action="rotate-right">顺时针 90°</button><button type="button" data-symbol-action="rotate-left">逆时针 90°</button>`);
  document.addEventListener("click",event=>{
    const button=event.target.closest("button[data-trigger], button[data-insert-kind], button[data-layout-action], button[data-symbol-action]");
    if(!button || button.disabled) return;
    const menu=button.closest(".workspace-menu");
    if(menu) menu.open=false;
    const {trigger,insertKind,layoutAction,symbolAction}=button.dataset;
    if(document.body.classList.contains("mode-vars")) {
      if(button.closest("#layout-menu")) { toast("请先切换到用户窗口",true); return; }
      if(insertKind || ["btn-cut","btn-copy","btn-paste","btn-delete-control","btn-add-win"].includes(trigger))
        $("#view-user").click();
    }
    if(insertKind) {
      if(!curWindowObj()) { toast("请先打开要插入构件的窗口",true); return; }
      addControl(insertKind);
    } else if(layoutAction) canvasCommand(layoutAction);
    else if(symbolAction) transformSymbols(symbolAction);
    else document.getElementById(trigger).click();
  });
  const workspaceMenus = $$(".workspace-menu");
  for (const menu of workspaceMenus) {
    const submenus=Array.from(menu.querySelectorAll("[data-submenu]"));
    for (const submenu of submenus) {
      const summary=submenu.querySelector("summary");
      let closeTimer;
      const open=()=>{
        for (const sibling of submenus) sibling.open=sibling===submenu;
      };
      submenu.addEventListener("pointerenter",()=>clearTimeout(closeTimer));
      summary.addEventListener("pointerenter",event=>{
        if(event.pointerType==="mouse") open();
      });
      submenu.addEventListener("pointerleave",event=>{
        if(event.pointerType!=="mouse") return;
        closeTimer=setTimeout(()=>{
          if(!submenu.querySelector(":focus-visible")) submenu.open=false;
        },150);
      });
      summary.addEventListener("click",event=>{
        if(event.pointerType==="mouse") { event.preventDefault(); open(); }
        else if(!submenu.open) for (const sibling of submenus) if(sibling!==submenu) sibling.open=false;
      });
      submenu.addEventListener("keydown",event=>{
        if(event.isComposing) return;
        if(event.target===summary && event.key==="ArrowRight") {
          event.preventDefault();
          open();
          submenu.querySelector("button,input")?.focus();
        } else if(submenu.open && ["ArrowLeft","Escape"].includes(event.key)) {
          event.preventDefault();
          submenu.open=false;
          summary.focus();
        }
      });
    }
    if(submenus.length) menu.addEventListener("toggle",()=>{
      if(!menu.open) for (const submenu of submenus) submenu.open=false;
    });
  }
  document.addEventListener("click", event => {
    workspaceMenus.forEach(menu => {
      if (!menu.contains(event.target)) menu.open = false;
    });
  });
  document.addEventListener("keydown", event => {
    if (event.defaultPrevented || event.key !== "Escape" || event.isComposing) return;
    const menu = workspaceMenus.find(menu => menu.open);
    if (menu) { menu.open = false; menu.querySelector("summary").focus(); }
  });
  const panelToggles = $$(".panel-toggle");
  const narrowPane = {tree:matchMedia("(max-width: 756px)"), inspector:matchMedia("(max-width: 576px)")};
  let viewSettings = {};
  try { viewSettings=JSON.parse(localStorage.getItem("mcgs-view-settings") || "{}") || {}; } catch (_) {}
  const saveViewSettings = () => {
    try { localStorage.setItem("mcgs-view-settings",JSON.stringify(viewSettings)); } catch (_) {}
  };
  const viewInputs=Object.fromEntries($$("[data-view]").map(input=>[input.dataset.view,input]));
  function showOverlay(key, open) {
    for (const toggle of panelToggles) {
      const name=toggle.dataset.panel, narrow=narrowPane[name].matches;
      const show=name===key && open;
      document.getElementById(toggle.getAttribute("aria-controls")).classList.toggle("panel-open",show);
      document.body.classList.toggle("hide-"+name,!narrow && viewSettings[name]===false);
      viewInputs[name].checked=narrow?show:viewSettings[name]!==false;
      toggle.setAttribute("aria-expanded",show);
    }
  }
  panelToggles.forEach(button=>button.onclick=()=>showOverlay(button.dataset.panel,button.getAttribute("aria-expanded")!=="true"));
  for (const [key,input] of Object.entries(viewInputs)) {
    input.checked=typeof viewSettings[key]==="boolean"?viewSettings[key]:input.checked;
    const apply=checked=>document.body.classList.toggle(key==="grid"?"show-grid":"hide-"+key,key==="grid"?checked:!checked);
    if(!narrowPane[key]) apply(input.checked);
    input.onchange=()=>{
      if(narrowPane[key]?.matches) { showOverlay(key,input.checked); return; }
      viewSettings[key]=input.checked;
      apply(input.checked);
      saveViewSettings();
    };
  }
  for (const media of Object.values(narrowPane)) media.addEventListener("change",()=>showOverlay("",false));
  showOverlay("",false);
  const gridSize=$("#view-grid-size");
  function setGridSize(value) {
    const size=Number.isFinite(value)?Math.round(Math.max(4,Math.min(100,value))):16;
    gridSize.value=size;
    document.body.style.setProperty("--grid-step",size+"px");
    return size;
  }
  setGridSize(viewSettings.gridSize);
  gridSize.onchange=()=>{
    viewSettings.gridSize=setGridSize(gridSize.valueAsNumber);
    saveViewSettings();
  };
  const viewMenu=$("#view-menu");
  function closeViewMenu(){
    viewMenu.open=false;
    viewMenu.querySelector("summary").focus();
  }
  viewMenu.addEventListener("change",closeViewMenu);
  gridSize.addEventListener("keydown",event=>{
    if(event.key!=="Enter" || event.isComposing) return;
    event.preventDefault();
    gridSize.blur();
    if(viewMenu.open) closeViewMenu();
  });
  for (const handle of $$(".pane-resizer")) {
    const side=handle.dataset.resize, pane=handle.parentElement, main=$("#main");
    const property="--"+side+"-width", key=side+"Width";
    const minimum=side==="tree"?150:175, direction=side==="tree"?1:-1;
    const currentWidth=()=>pane.getBoundingClientRect().width/uiScale;
    const maximum=()=>Math.max(minimum,Math.floor(main.clientWidth*(narrowPane[side].matches ? .8 : .42)));
    const updateWidth=(value,persist=false)=>{
      const width=Math.round(Math.max(minimum,Math.min(maximum(),value)));
      document.body.style.setProperty(property,width+"px");
      handle.setAttribute("aria-valuenow",width);
      if(persist) { viewSettings[key]=width; saveViewSettings(); }
    };
    if(Number.isFinite(viewSettings[key])) document.body.style.setProperty(property,viewSettings[key]+"px");
    handle.addEventListener("focus",()=>{
      handle.setAttribute("aria-valuemin",minimum);
      handle.setAttribute("aria-valuemax",maximum());
      handle.setAttribute("aria-valuenow",Math.round(currentWidth()));
    });
    handle.addEventListener("pointerdown",event=>{
      if(event.button!==0) return;
      event.preventDefault();
      const start=event.clientX,width=currentWidth();
      handle.classList.add("dragging");
      main.classList.add("resizing");
      const move=next=>{
        if(next.pointerId===event.pointerId) updateWidth(width+(next.clientX-start)*direction/uiScale);
      };
      const finish=next=>{
        if(next instanceof PointerEvent && next.pointerId!==event.pointerId) return;
        updateWidth(currentWidth(),true);
        handle.classList.remove("dragging");
        main.classList.remove("resizing");
        window.removeEventListener("pointermove",move,true);
        window.removeEventListener("pointerup",finish,true);
        window.removeEventListener("pointercancel",finish,true);
        window.removeEventListener("blur",finish);
      };
      window.addEventListener("pointermove",move,true);
      window.addEventListener("pointerup",finish,true);
      window.addEventListener("pointercancel",finish,true);
      window.addEventListener("blur",finish);
    });
    handle.ondblclick=()=>{
      document.body.style.removeProperty(property);
      delete viewSettings[key];
      handle.setAttribute("aria-valuenow",Math.round(currentWidth()));
      saveViewSettings();
    };
    handle.onkeydown=event=>{
      if(!["ArrowLeft","ArrowRight","Home","End"].includes(event.key))return;
      event.preventDefault();
      event.stopPropagation();
      const width=event.key==="Home"?minimum:event.key==="End"?maximum():currentWidth()+(event.key==="ArrowLeft"?-10:10)*direction;
      updateWidth(width,true);
    };
  }
  $$("[data-canvas-command]").forEach(button => button.onclick = () => {
    canvasCommand(button.dataset.canvasCommand);
  });
  const controlNameToggle = $("#show-control-names");
  try { showControlNames = localStorage.getItem("mcgs-control-names") === "1"; } catch (_) {}
  controlNameToggle.checked = showControlNames;
  controlNameToggle.onchange = () => {
    showControlNames = controlNameToggle.checked;
    try { localStorage.setItem("mcgs-control-names", showControlNames ? "1" : "0"); } catch (_) {}
    paintSelection();
  };

  // ---------- 导出进度弹窗 ----------
  let emTimer=null, emStart=0, emAutoClose=null, emProgTimer=null;
  // 分阶段进度（与后端 export_mcp 的 _export_progress 打点一一对应）
  const EM_STAGES=[
    ["check","工程检查"],
    ["diff","核对差异"],
    ["spec","准备变更"],
    ["write","生成 MCP"],
    ["verify","回读核验"],
    ["publish","保存文件"],
  ];
  function emRenderStages(current, failed=false){
    const box=$("#em-stages");
    const index=current==="done" ? EM_STAGES.length : EM_STAGES.findIndex(([stage])=>stage===current);
    const states={done:["✓","已通过"],doing:["●","正在处理"],fail:["×","失败"],wait:["○","未开始"]};
    box.innerHTML=EM_STAGES.map(([,label],i)=>{
      const state=i<index ? "done" : i===index ? (failed ? "fail" : "doing") : "wait";
      const [icon, status]=states[state];
      return `<li class="${state}" aria-label="${label} ${status}"><span aria-hidden="true">${icon}</span>${label}</li>`;
    }).join("");
  }
  function renderExportFailure(target, problem){
    const problems=Array.isArray(problem.issues) ? problem.issues : [];
    target.innerHTML=`<strong>${esc(problem.message)}</strong>
      ${problems.length ? `<ul>${problems.map(item=>`<li>${esc(item)}</li>`).join("")}</ul>` : ""}
      ${problem.action ? `<p>${esc(problem.action)}</p>` : ""}`;
  }
  function emPollStart(){
    clearInterval(emProgTimer);
    emProgTimer=setInterval(async()=>{
      try{
        const r=await api("/api/export/progress");
        if(!emProgTimer||!r?.active) return;
        const bar=$("#em-bar");
        bar.className="";
        bar.style.width=Math.max(4, r.pct|0)+"%";
        $("#em-stage").textContent=r.msg||"";
        emRenderStages(r.stage);
      }catch(e){}
    },300);
  }
  function emPollStop(){ clearInterval(emProgTimer); emProgTimer=null; }
  let activeExport=null;
  function emShow(){
    $("#export-modal").classList.remove("hidden");
    $("#em-icon").textContent="⏳";
    $("#em-title").textContent="生成 MCP 工程";
    const bar=$("#em-bar"); bar.className="indet"; bar.style.width="8%";
    $("#em-stage").textContent="正在提交导出…";
    emRenderStages("check");
    $("#em-err").classList.add("hidden"); $("#em-err").textContent="";
    $("#em-countdown").classList.add("hidden");
    $("#em-open-folder").classList.add("hidden");  // 生成中不显示
    $("#em-close").disabled=false;
    $("#em-close").textContent="取消导出";
    $("#em-time").textContent="0.0s";
    emStart=Date.now();
    clearInterval(emTimer);
    emTimer=setInterval(()=>{ $("#em-time").textContent=((Date.now()-emStart)/1000).toFixed(1)+"s"; },100);
    clearTimeout(emAutoClose);
    emPollStart();          // 2026-11-24 设计要求：分阶段真实进度（后端打点 + 轮询）
  }
  function emFinish(ok, info){
    clearInterval(emTimer); emPollStop();
    activeExport=null;
    $("#em-close").textContent="关闭";
    const secs=((Date.now()-emStart)/1000).toFixed(1);
    $("#em-time").textContent=secs+"s";
    const bar=$("#em-bar");
    if(ok){
      $("#em-icon").textContent="✅"; $("#em-title").textContent="导出完成";
      bar.className="done"; bar.style.width="100%";
      $("#em-stage").textContent=`MCP 工程已生成（用时 ${secs}s）`;
      emRenderStages("done");   // 全部阶段点亮
      if(info.deliver) $("#em-path").textContent=info.deliver;
      if(info.mode) $("#em-mode").textContent=info.mode;
      $("#em-open-folder").classList.remove("hidden");  // 成功才给打开文件夹
    } else {
      $("#em-icon").textContent="❌"; $("#em-title").textContent="导出失败";
      bar.className="fail";
      const step=EM_STAGES.find(([stage])=>stage===info.stage) || EM_STAGES[0];
      $("#em-stage").textContent=step[1]+"未完成";
      emRenderStages(step[0],true);
      renderExportFailure($("#em-err"),info);
      $("#em-err").classList.remove("hidden");
      $("#em-close").disabled=false;
      $("#em-close").focus();
      return;
    }
    $("#em-close").disabled=false;
    // 10 秒倒计时自动关闭（可手动关）
    let left=10;
    const cd=$("#em-countdown");
    cd.classList.remove("hidden");
    cd.textContent=`${left}s 后自动关闭`;
    clearInterval(emAutoClose);
    emAutoClose=setInterval(()=>{
      left--;
      if(left<=0){ clearInterval(emAutoClose); emHide(); return; }
      cd.textContent=`${left}s 后自动关闭`;
    },1000);
    // hover 时不自动关，给用户时间看路径
    $("#export-modal").onmouseenter=()=>{ clearInterval(emAutoClose); cd.textContent="已暂停自动关闭（点关闭按钮）"; };
  }
  function emHide(){
    clearInterval(emTimer); clearInterval(emAutoClose); emPollStop();
    $("#export-modal").classList.add("hidden");
    $("#export-modal").onmouseenter=null;
  }
  $("#em-close").onclick=async()=>{
    const job=activeExport;
    if(!job){ emHide(); return; }
    const button=$("#em-close");
    button.disabled=true;
    button.textContent="正在取消…";
    try{
      const reply=await api("/api/export/cancel",job,{allowFail:true});
      if(activeExport!==job || reply.ok) return;
      $("#em-stage").textContent=reply.error;
    }catch{
      if(activeExport!==job) return;
      $("#em-stage").textContent="未收到取消结果，请重试";
    }
    button.disabled=false;
    button.textContent="取消导出";
  };
  $("#em-open-folder").onclick=async()=>{
    try{
      const r=await api("/api/reveal",{});
      if(!r.ok) throw new Error(r.error||"打开失败");
      // 回显实际打开的路径，便于核对（不自动关弹窗）
      const st=$("#em-stage");
      st.textContent = (r.selected?"已在资源管理器中选中文件：":"已打开目录：") + (r.opened_path||r.folder||"")
                     + (r.note?`（${r.note}）`:"");
      st.style.color="#1a7f37";
    }catch(e){ toast(e.message,true); }
  };

  function confirmModal(text) {
    return new Promise((resolve) => {
      const mask = document.createElement("div");
      mask.className = "modal-mask";
      mask.innerHTML = `<div class="modal-box">
        <div class="mb-title">请确认</div>
        <div class="mb-body" style="white-space:pre-wrap;line-height:1.7;max-height:60vh;overflow:auto"></div>
        <div class="mb-actions">
          <button class="mb-cancel">取消</button>
          <button class="mb-ok primary">确认执行</button>
        </div></div>`;
      mask.querySelector(".mb-body").textContent = text;
      document.body.appendChild(mask);
      const close = (v) => { mask.remove(); resolve(v); };
      mask.querySelector(".mb-cancel").onclick = () => close(false);
      mask.querySelector(".mb-ok").onclick = () => close(true);
      mask.onclick = (e) => { if (e.target === mask) close(false); };
    });
  }

  function confirmMcpImport(existing) {
    return new Promise(resolve=>{
      const mask=document.createElement("div");
      mask.className="modal-mask";
      mask.innerHTML=`<div class="modal-box" role="dialog" aria-modal="true" aria-labelledby="mcp-import-title">
        <div class="mb-title" id="mcp-import-title">已存在同名工程 JSON</div>
        <div class="mb-body">覆盖会从所选 MCP 重新生成编辑器工程。${existing ? `<div class="hint">${esc(existing)}</div>` : ""}</div>
        <div class="mb-actions">
          <button type="button" data-import-choice="cancel">取消</button>
          <button type="button" data-import-choice="existing">打开原有 JSON</button>
          <button type="button" data-import-choice="replace" class="primary">覆盖 JSON</button>
        </div></div>`;
      document.body.append(mask);
      mask.querySelector('[data-import-choice="existing"]').focus();
      const finish=choice=>{mask.remove();resolve(choice);};
      mask.onkeydown=event=>{if(event.key==="Escape") finish(null);};
      mask.onclick=event=>{
        const action=event.target.closest("[data-import-choice]")?.dataset.importChoice;
        if(action || event.target===mask) finish(!action || action==="cancel" ? null : action);
      };
    });
  }

  // ---------- 导出 MCP 弹窗（2026-11-24 设计要求：单按钮 → 弹窗内检查 + JSON/MCP 对比 + 更新/覆盖） ----------
  function incrementalEffects(diff, review, rows, selections) {
    const groups = {remove: [], change: [], add: [], keep: []};
    const affectsExisting = row => row.can_export && row.path.at(-1) !== "variable" &&
      (row.auto_export || row.state === "json" || selections.includes(row.id));
    for (const row of rows.filter(row => affectsExisting(row) && row.path.at(-1) === "controlOrder")) {
      groups.change.push({path:[row.path[1]], detail:row.order_summary || "调整构件层级"});
    }
    const fields = rows.filter(row => affectsExisting(row) && row.path.at(-1) !== "controlOrder").map(row => ({
      path: row.kind ? [row.path[1], row.kind, row.path[2], row.title] : [...row.path.slice(1, -1), row.title],
      before: row.mcp, after: row.json, reference: "当前 MCP",
    }));
    const fieldKey = path => JSON.stringify(path.length === 4 ? [path[0], path[2], path[3]] : path);
    const observed = new Set(fields.map(item => fieldKey(item.path)));
    const candidates = [...fields, ...review.filter(item => !observed.has(fieldKey(item.path)))
      .map(item => ({...item, reference: "上次导出 JSON"}))];
    const empty = value => value == null || value === "" || value === false ||
      Array.isArray(value) && value.length === 0;
    const unset = value => value == null || value === "" || Array.isArray(value) && value.length === 0;
    const reduced = (before, after) => empty(after) && !empty(before) ||
      Array.isArray(before) && Array.isArray(after) && (after.length < before.length ||
        after.some((value, index) => before[index]?.enabled === true && value?.enabled === false));
    const modifications = new Map();
    const newWindows = new Set(diff.windows?.only_json || []);
    const newControls = new Set((diff.controls?.only_json || []).map(item => JSON.stringify([item.window, item.control])));
    for (const item of candidates) {
      const {path, before, after} = item;
      if (unset(before) && unset(after) || JSON.stringify(before) === JSON.stringify(after)) continue;
      if (path.length === 4 && (newWindows.has(path[0]) || newControls.has(JSON.stringify([path[0], path[2]])))) continue;
      const storageOff = path.at(-1) === "存盘/方式" && before && !after;
      if (storageOff || reduced(before, after)) {
        const explanation = storageOff || after === false ? "更新后停用" :
          empty(after) ? "更新后清除该设置" : "更新后减少或停用部分条目";
        groups.remove.push({...item, explanation});
      } else {
        const objectPath = path.slice(0, -1);
        const key = JSON.stringify(objectPath);
        if (!modifications.has(key)) modifications.set(key, {path:objectPath, fields:new Set()});
        modifications.get(key).fields.add(path.at(-1));
      }
    }
    for (const {path, fields} of modifications.values()) {
      groups.change.push({path, detail:`修改${[...fields].join("、")}`});
    }
    for (const [key, label] of [["windows", "窗口"], ["controls", "构件"], ["variables", "变量"]]) {
      const display = (item, side) => typeof item === "string" ? [label, item] :
        [item.window, diff.controls?.types?.[side]?.[item.window]?.[item.control] || label, item.control];
      const added = key === "variables" ? rows.filter(row => row.can_export && row.path.at(-1) === "variable")
        .map(row => row.path[1]) : diff[key]?.only_json || [];
      groups.add.push(...added.map(item => ({path:display(item,"json"), detail:`在 MCP 中新增${label}`})));
      const renamed = new Set(review.filter(item => item.path.at(-1) === `${label}名称`).map(item => item.before));
      for (const item of (diff[key]?.only_mcp || []).filter(item => !renamed.has(item))) {
        if (key === "controls") {
          if (!(diff.windows?.only_mcp || []).includes(item.window)) {
            groups.remove.push({path:display(item,"mcp"), detail:"在 MCP 中删除构件，此构件当前仅存在于 MCP"});
          }
        } else groups.keep.push({path:display(item,"mcp"), detail:`仅存在于 MCP，增量后仍保留此${label}`});
      }
    }
    return groups;
  }

  function exportValue(value) {
    if (value == null || value === "" || Array.isArray(value) && !value.length) return "未设置";
    if (typeof value === "boolean") return value ? "开启" : "关闭";
    if (Array.isArray(value)) return value.map(exportValue).join("、");
    if (typeof value !== "object") return String(value);
    const names = {target:"目标", bit:"位号", expression:"表达式", mode:"模式", enabled:"已启用",
      value:"阈值", text:"文字", level:"级别", group:"报警组", trigger:"触发误差", release:"恢复误差",
      index:"索引", members:"成员", minValue:"下限", maxValue:"上限", binding:"绑定变量"};
    const actions = {openWindow:"打开窗口", closeWindow:"关闭窗口", print:"打印", exit:"退出运行环境",
      set1:"置 1", set0:"置 0", invert:"取反", press_release_1_0:"按下置 1、抬起置 0", press_release_0_1:"按下置 0、抬起置 1"};
    return Object.entries(value).map(([key, data]) => key === "action" ? actions[data] || data :
      `${names[key] || key} ${exportValue(data)}`).join(" · ") || "未设置";
  }

  function exportEffectsHTML(groups) {
    const sections = [["remove", "将删除的对象或减少的功能"], ["change", "将修改的内容"], ["add", "将新增的内容"], ["keep", "增量后保留"]];
    return sections.filter(([key]) => groups[key].length).map(([key, label]) =>
      `<details class="export-effects export-effects--${key}" ${key === "remove" || key === "change" || key === "keep" ? "open" : ""}>
        <summary>${label}<span>${groups[key].length} 项</span></summary>
        <ul>${groups[key].map(item => `<li><strong>${esc(item.path.join(" / "))}</strong>${item.detail ?
          `<div class="export-effect-detail">${esc(item.detail)}</div>` :
          `${item.explanation ? `<div class="export-effect-explanation">${esc(item.explanation)}</div>` : ""}<dl><dt>${esc(item.reference)}</dt><dd>${esc(exportValue(item.before))}</dd><dt>更新后</dt><dd>${esc(exportValue(item.after))}</dd></dl>`}</li>`).join("")}</ul>
      </details>`).join("") || '<p class="export-empty">未发现可预览的增量改动。</p>';
  }

  async function openExportDialog({previewOnly=false,incrementalOnly=false}={}){
    const openId=openedProjectId;
    if(!await flushPatches()||openId!==openedProjectId) return;
    const mask = document.createElement("div");
    mask.className = "modal-mask";
    mask.innerHTML = `<div class="modal-box export-modal" role="dialog" aria-modal="true" aria-labelledby="export-title">
      <div id="export-title" class="mb-title">导出 MCP</div>
      <div class="mb-body export-body">
        <div id="eg-target" class="export-target"></div>
        <div id="eg-check" class="export-check" role="status">正在检查工程…</div>
        <section id="eg-plan" class="export-plan" hidden>
          <h3>增量更新预览</h3>
          <div id="eg-diff">正在核对 MCP…</div>
          <section id="eg-decisions" class="export-decisions" hidden><h3>选择是否采用 JSON</h3>
            <p>勾选后，本次增量会把所选内容写入 MCP。</p><div id="eg-sync"></div></section>
        </section>
      </div>
      <div id="eg-confirm" class="export-confirm" role="status" hidden>请核对上方改动，再确认增量更新。</div>
      <div class="mb-actions export-actions">
        <button class="mb-cancel">取消</button>
        <button id="eg-full" class="btn-danger" disabled title="按 JSON 重建 MCP，JSON 描述不了的内容会丢失">完整重建</button>
        <button id="eg-update" class="primary" disabled title="保留 MCP 基础工程，按 JSON 更新窗口/构件/变量">增量更新</button>
      </div></div>`;
    document.body.appendChild(mask);
    const close = () => mask.remove();
    mask.querySelector(".mb-cancel").onclick = close;
    mask.onclick = e => { if (e.target === mask) close(); };
    const updBtn = mask.querySelector("#eg-update");
    const fullBtn = mask.querySelector("#eg-full");
    if(incrementalOnly) fullBtn.hidden=true;
    if(incrementalOnly && !previewOnly) mask.querySelector("#export-title").textContent="增量导出确认";
    if(previewOnly){
      mask.querySelector("#export-title").textContent="JSON 待导出差异";
      mask.querySelector(".mb-cancel").textContent="关闭";
    }
    const syncList = mask.querySelector("#eg-sync");
    const runExport = async (mode, label, confirmed, sync) => {
      close();
      if(openId!==openedProjectId){ toast("工程已切换，请重新检查后再导出",true); return; }
      $("#em-path").textContent = cr.deliver || "—";
      $("#em-mode").textContent = label;
      activeExport={job_id:crypto.randomUUID(),expect_open_id:openId};
      emShow();
      setStatus(label + "…");
      try {
        const r = await api("/api/update_mcp", { mode, confirmed, sync, ...activeExport }, { allowFail: true });
        if(r.cancelled){
          activeExport=null;
          emHide();
          setStatus("已取消导出");
          toast("已取消导出，目标 MCP 未更新");
          return;
        }
        if (!r.ok) {
          emFinish(false, r.failure || (r.project_changed
            ? {stage:"check",message:"工程已切换。",action:"回到当前工程，重新打开导出预览。"}
            : {stage:"write",message:"无法生成 MCP。",action:"重新核对改动后重试。"}));
          setStatus(label + "失败", true);
          return;
        }
        emFinish(true, { deliver: r.deliver || cr.deliver, mode: label });
        await refresh(true);
        setStatus(label + "完成");
        const pending = r.report?.pending?.length || 0;
        if (pending) toast(`已保留 MCP 中待处理的 ${pending} 项差异`);
        if (r.report?.warnings?.length) toast(r.report.warnings[0], true);
      } catch (e) {
        emFinish(false, {stage:"check",message:"未收到导出结果。",action:"检查编辑器连接，并核对目标文件后再重试。"});
        setStatus(label + "失败", true);
      }
    };
    fullBtn.onclick = async () => {
      if(cr.diff?.has_mcp===false){
        runExport("full", "完整重建", true, {target_sha256:cr.sync?.target_sha256, preview_token:cr.sync?.preview_token});
        return;
      }
      const extras = [...(cr.diff?.windows?.only_mcp || []).map(name => `窗口 / ${name}`),
        ...(cr.diff?.controls?.only_mcp || []).map(item => [item.window, cr.diff.controls.types?.mcp?.[item.window]?.[item.control] || "构件", item.control].join(" / ")),
        ...(cr.diff?.variables?.only_mcp || []).map(name => `变量 / ${name}`)];
      const ok = await confirmModal("完整重建将按工程 JSON 重新生成 MCP。原 MCP 将归档。" +
        (extras.length ? `\n\n以下对象将从新 MCP 移除：\n${extras.join("\n")}` : "") +
        "\n\nMCP 独有变量仅在增量更新时保留。未纳入重建范围的原工程功能可能丢失。确认重建？");
      if (!ok) return;
      runExport("full", "完整重建", true, { target_sha256:cr.sync?.target_sha256, preview_token:cr.sync?.preview_token });
    };
    // 并行检查 + 对比
    const [vr, cr] = await Promise.all([
      api("/api/validate", {expect_open_id:openId}, {allowFail:true}).catch(() => ({ok:false})),
      api("/api/check_mcp", {expect_open_id:openId}, {allowFail:true}).catch(() => ({ok:false})),
    ]);
    const errs = vr.ok ? (vr.errors || []) : [vr.project_changed ? "工程已切换，请重新检查。" : "无法完成工程检查，请检查编辑器连接。"];
    const warns = vr.warnings || [], missing = vr.missing_vars || [];
    const ck = mask.querySelector("#eg-check");
    const issues = [...errs, ...missing.map(x => `未建变量：${[x.window, x.control, x.field, x.name].filter(Boolean).join(" / ")}`)];
    const suggestions = vr.suggestions || [];
    const notes = checkRows("warning", warns) + checkRows("suggestion", suggestions);
    const totals = [[warns, "提醒"], [suggestions, "建议"]].filter(([items]) => items.length)
      .map(([items, label]) => `${items.length} 条${label}`).join("，");
    ck.innerHTML = (issues.length ? checkRows("error", issues) : checkRows("normal", ["工程检查通过"])) +
      (notes ? `<details><summary>${totals}</summary>${notes}</details>` : "");
    const d = cr.diff || {};
    const sync = cr.sync || {};
    const rows = (sync.rows || []).filter(row => row.can_export && !row.auto_export && row.state !== "json")
      .map(row => ({...row, compact:false, can_import:false}));
    renderSyncRows(syncList, rows, false);
    mask.querySelector("#eg-decisions").hidden = !rows.length;
    const confirm = mask.querySelector("#eg-confirm");
    updBtn.hidden = previewOnly || d.has_mcp===false;
    if (d.has_mcp===false) mask.querySelector("#eg-plan > h3").textContent = "生成方式";
    const compared = d.has_mcp === false || d.comparison_ok === true;
    const valid = errs.length === 0 && missing.length === 0;
    const dd = mask.querySelector("#eg-diff");
    let armed = false;
    const selections = () => selectedSyncRows(syncList, rows, "export");
    const renderEffects = () => {
      const groups = incrementalEffects(d, sync.review || [], sync.rows || [], selections());
      dd.innerHTML = exportEffectsHTML(groups);
      return groups;
    };
    syncList.addEventListener("change", () => {
      if (!compared || sync.error) return;
      armed = false;
      confirm.hidden = true;
      updBtn.textContent = "增量更新";
      renderEffects();
    });
    updBtn.onclick = async () => {
      const items = selections();
      if (rows.some(row => row.state === "conflict" && !items.includes(row.id))) {
        confirm.textContent="请先处理两边都已修改的内容。勾选「采用 JSON」后再更新，或关闭并从 MCP 同步。";
        confirm.hidden=false;
        return;
      }
      const groups = incrementalEffects(d, sync.review || [], sync.rows || [], items);
      const noSelection=rows.length>0 && !items.length;
      if (!armed && (groups.remove.length || groups.change.length || noSelection)) {
        confirm.textContent=noSelection
          ? "未勾选「采用 JSON」，这些差异会保留 MCP 的值。若要写入，请先勾选。"
          : "请核对上方改动，再确认增量更新。";
        armed = true;
        confirm.hidden = false;
        updBtn.textContent = "确认增量更新";
        return;
      }
      runExport("fast", "增量更新", armed, {
        token:sync.token, target_sha256:sync.target_sha256,
        items,
      });
    };
    mask.querySelector("#eg-target").innerHTML = `<span>输出位置</span> ${esc(cr.deliver || "—")}` +
      (cr.source && cr.source !== cr.deliver ? `<br><span>基础 MCP</span> ${esc(cr.source)}` : "");
    mask.querySelector("#eg-plan").hidden = false;
    if (!compared || sync.error) {
      dd.classList.add("em-err");
      renderExportFailure(dd,sync.failure || cr.failure || {message:"无法核对 MCP。",action:"确认基础 MCP 可以打开后，再检查差异。"});
    }
    else if (d.has_mcp === false) dd.textContent = "这个工程还没有 MCP。首次导出请选择完整重建。";
    else renderEffects();
    fullBtn.disabled = !compared || !valid || !sync.preview_token || !!sync.error;
    updBtn.disabled = !compared || !valid || d.has_mcp === false || cr.has_baseline === false || !!sync.error;
  }

  // 导出 MCP：弹窗（检查 + 对比 + 更新/覆盖，2026-11-24 设计要求单按钮方案——快档=更新、全档=覆盖）
  $("#btn-export-mcp").onclick = () => openExportDialog();
  document.addEventListener("compositionstart", () => { composing = true; });
  document.addEventListener("compositionend", () => { composing = false; });
  document.addEventListener("contextmenu", event => { if (project) event.preventDefault(); });
  document.addEventListener("keydown", event => {
    if (event.defaultPrevented || composing || event.isComposing || event.keyCode === 229 || event.altKey || !project) return;
    if (event.target.closest?.("input, select, textarea, [contenteditable]:not([contenteditable=false])")) return;
    if ($$("dialog[open], .modal-mask").some(el => el.getClientRects().length)) return;
    const key = event.key.toLowerCase();
    const ctrl = event.ctrlKey || event.metaKey;
    if (ctrl && (key === "z" || key === "y")) {
      event.preventDefault();
      editHistory(key === "y" || event.shiftKey ? "redo" : "undo");
      return;
    }
    if (historyBusy) return;
    if (ctrl && key === "a") {
      event.preventDefault();
      if (!document.body.classList.contains("mode-vars")) {
        setSelection(editableControls().map(control => control.name)); displaySelection();
      }
      return;
    }
    if (document.body.classList.contains("mode-vars")) { realtime.handleKey(event); return; }
    if (!curWindowObj() || dragging) return;
    if (ctrl && ["c", "x", "v"].includes(key)) {
      if(key==="c" && (!selected || !$("#canvas").matches(":hover"))) return;
      event.preventDefault();
      if (key === "v") pasteSelection();
      else copySelection(key === "x");
    } else if (["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)) {
      if (!selected && !ctrl) return;
      event.preventDefault();
      arrowGeometry(event);
    } else if ((event.key === "Delete" || event.key === "Backspace") && selected) {
      event.preventDefault(); deleteControl();
    }
  });

  installBlurGuard();
  loadDefaults();
  bindSideTabs();
  bindAreaTabs();          // 两大区切换（用户窗口 / 实时数据）
  bindWinAdd();
  bindValidate();
  // 「检查」按钮（基础/功能行右侧）：检查当前构件全部变量引用
  { const _vb=$("#btn-insp-vcheck"); if(_vb) _vb.onclick=()=>showCtlVarCheck(); }
  bindVarAdd();
  bindProjectSwitcher();
  bindWelcome();           // 空载体欢迎页：新建（选目录+输名称）/ 打开已有项目
  // ?side=vars 直接打开变量面板（便于测试/深链）
  try{
    const _side=new URLSearchParams(location.search).get("side");
    if(_side==="vars"){
      const _b=[...document.querySelectorAll(".side-tab")].find(x=>x.dataset.side==="vars");
      if(_b) _b.click();
    }
  }catch(e){}
  // ?view=vars 直接进入实时数据区（便于测试/深链）
  try{
    const _view=new URLSearchParams(location.search).get("view");
    if(_view==="vars"){
      const _b=[...document.querySelectorAll("#area-tabs .area-tab")].find(x=>x.dataset.area==="vars");
      if(_b) _b.click();
    }
  }catch(e){}
  loadAssets();            // 素材列表（图片组下拉/缺失判断依赖）
  refresh(true);
  pollTimer=setInterval(()=>refresh(),1200);
})();

// ---------- 打开项目时的同步状态提示（2026-11-21 设计要求：核对 json 与 mcp 一致性） ----------


