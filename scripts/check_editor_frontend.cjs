const fs=require('fs'),assert=require('assert'),path=require('path');
const text=fs.readFileSync(path.join(__dirname,'../editor/static/app.js'),'utf8');
const windowSorting=text.slice(text.indexOf('  const WINDOW_COLLATOR='),text.indexOf('  function renderWindowOrdering('));
const sortWindows=new Function(windowSorting+';return orderedWindows;')();
const windows=[{name:'A10_参数',wid:10},{name:'A02_首页',wid:2},{name:'A01_封面',wid:1},{name:'A11_辅助'}];
assert.deepStrictEqual(sortWindows(windows,{mode:'asc'}).map(w=>w.wid),[1,2,10,undefined]);
assert.deepStrictEqual(sortWindows(windows,{mode:'desc'}).map(w=>w.wid),[undefined,10,2,1]);
for(const mode of ['default','custom']){
  assert.deepStrictEqual(sortWindows(windows,{mode,order:[{name:'A01_封面',wid:1}]}),windows);
}
assert.deepStrictEqual(windows.map(w=>w.wid),[10,2,1,undefined]);
function body(name,next){const a=text.indexOf('  function '+name+'('),b=text.indexOf('  function '+next+'(',a);assert(a>=0&&b>a);return text.slice(a,b);}
const {arrangeGeometry,layerOrder} = new Function(body('rectEdges','beginCanvasGesture') +
  body('arrangeGeometry','canvasCommand') + ';return {arrangeGeometry,layerOrder};')();
assert.deepStrictEqual(layerOrder(['a','b','c','d','e'],['b','c'],'raise'),['a','d','b','c','e']);
assert.deepStrictEqual(layerOrder(['a','b','c','d','e'],['b','c'],'lower'),['b','c','a','d','e']);
assert.deepStrictEqual(layerOrder(['a','b','c','d'],['c','a'],'front'),['b','d','a','c']);
assert.deepStrictEqual(layerOrder(['a','b','c','d'],['d','b'],'back'),['b','d','a','c']);
const positions = [{name:'a',rect:[0,0,20,10]}, {name:'b',rect:[25,20,15,12]}, {name:'c',rect:[100,80,30,20]}];
assert.deepStrictEqual(arrangeGeometry(positions,'spread-x'),[['b',[53,20,15,12]]]);
assert.deepStrictEqual(arrangeGeometry(positions,'spread-y'),[['b',[25,39,15,12]]]);
assert.deepStrictEqual(arrangeGeometry(positions,'center-both'),[['a',[105,85,20,10]],['b',[108,84,15,12]]]);
assert.deepStrictEqual(arrangeGeometry([{name:'line',rect:[24,5,-20,0]},positions[2]],'left'),[['line',[120,5,-20,0]]]);
const states=Array.from({length:16},(_,i)=>({text:'S'+i,fontSize:14+i}));
for(const kind of ['动画按钮','动画显示'])for(const i of [0,9,10,15,99]){
 const fn=new Function('ctlState','imageForState',body('ctlStateOf','stateOf')+';return ctlStateOf;')(i,()=>null);
 const got=fn({kind,states});assert.equal(got.text,'S'+Math.min(i,15));assert.equal(got.fontSize,14+Math.min(i,15));
}
const buttonViews=new Function('ctlState','stateIndex','imageForState',
  body('standardButtonText','setState')+';return [ctlStateOf,stateOf];')(0,0,()=>null);
for(const view of buttonViews){
  const legacy={kind:'标准按钮',text:'开 / 关机'};
  assert.deepStrictEqual([view(legacy,0).text,view(legacy,1).text],['开','关机']);
  const explicit={...legacy,up:{text:'开 / 关机'},down:{text:''}};
  assert.deepStrictEqual([view(explicit,0).text,view(explicit,1).text],['开 / 关机','']);
  const partial={...legacy,down:{text:'关闭 / 停止'}};
  assert.deepStrictEqual([view(partial,0).text,view(partial,1).text],['开 / 关机','关闭 / 停止']);
}
const expr=new Function(body('exprIssues','isPlainNumber')+';return exprIssues;')();
for(const s of ['(value >= 2) AND (other < 10.5)','value <> 0','value <= -2','Abs(value) + 2','value * -2'])assert.deepStrictEqual(expr(s),[],s);
assert(expr('value +').length&&expr('(value').length&&expr('value */ 2').length);
const names=new Function('VAR_KEYWORDS',body('extractVarNames','varCheckBtnHtml')+';return extractVarNames;')(new Set(['AND','OR','NOT','MOD','DIV','TRUE','FALSE']));
assert.deepStrictEqual(names('Abs(value) + other AND $Year > 2020'),['value','other']);
assert.deepStrictEqual(names('温度3 + 1e-6 + 报警阈值20'),['温度3','报警阈值20']);
assert(text.includes('data-combo-canvas="show"')&&text.includes('data-combo-canvas="drop"')&&text.includes('data-combo-preview="${side}"'));
const types=require('../assets/defaults/system-variables.json');
const typeHelpers=text.slice(text.indexOf('  const varKindOf ='),text.indexOf('  // ---------- 变量引用检查'));
const typeIssues=new Function('project','COMP_DEFAULTS',typeHelpers+body('systemOutputType','outputTypeIssues')+body('outputTypeIssues','refreshOutputTypeHint')+';return outputTypeIssues;')({variables:[{name:'integer',kind:1},{name:'float',kind:2},{name:'string',kind:3},{name:'group',type:'组对象'}]},{system_variables:types});
assert.deepStrictEqual(typeIssues('float','switch'),[]);
assert.deepStrictEqual(typeIssues('Len(string) + integer','number'),[]);
assert(typeIssues('string','number').length);
assert(typeIssues('group','number').length);
for (const expression of ['$Date', '$Time', '$Date+" "+$Time', '$UserName']) {
  assert.deepStrictEqual(typeIssues(expression, 'string'), []);
  assert(typeIssues(expression, 'number').length);
}
assert.deepStrictEqual(typeIssues('$Year','number'),[]);
assert(typeIssues('$Year','string').length);
assert(!text.includes('data-system-output') && !text.includes('data-script-preset'));
assert(text.includes('let text=c.text??"";'));
const editSegment=new Function(body('editSegmentValue','ctlStateCount')+';return editSegmentValue;')();
const originalStates=[{value:-2,text:'low',image:'low.png'},{value:1,text:'mid'},{value:4,text:'high'}];
const changedSegment=editSegment(originalStates,0,5.5);
assert.equal(changedSegment.index,2);
assert.deepStrictEqual(changedSegment.states.map(s=>s.value),[1,4,5.5]);
assert.equal(changedSegment.states[2].image,'low.png');
assert.equal(originalStates[0].value,-2);
assert.throws(()=>editSegment(originalStates,0,1+1e-10));
const canReference=new Function(body('canReferenceWindow','controlsFor')+';return canReferenceWindow;')();
const referenceWindows=[{name:'host'},{name:'shared'},{name:'other',refWindow:'host'}];
assert(canReference('host','shared',referenceWindows));
assert(!canReference('host','other',referenceWindows));
assert(!canReference('host','host',referenceWindows));
const order=new Intl.Collator('en',{numeric:true,sensitivity:'base'});
const namesToSort=['B12_name','A10_name','A02_name','B01_name','A00_name'];
assert.deepStrictEqual([...namesToSort].sort(order.compare),['A00_name','A02_name','A10_name','B01_name','B12_name']);
assert(text.includes('t.innerHTML=orderedWindows().map'));
assert(!text.includes('data-image-default')&&!text.includes('hasSysDefault'));
assert(!text.includes('id="btn-add-win"'));
assert(!text.includes('<select data-prop="outputType"'));
assert(!text.includes('<select data-prop="numberFormat"'));
assert(text.includes('data-prop="minIntegerDigits"'));
assert(/data-prop="maxSignificantDigits".*min="0" max="16" step="1".*disAttr\(on\)/.test(text));
assert(text.includes('setProp(w0.name,null,path,value)'));
assert(text.includes('class="choice-row label-numeric-kind"'));
assert(text.includes('if(format!==3)')&&text.includes('class="choice-row label-integer-radix"'));
assert(text.includes('name="initial" value="0"') && !text.includes('fields.initial.placeholder'));
assert(/class="variable-name-row">[^]*?name="name"[^]*?name="hold"[^]*?<\/div>/.test(text));
const newVariableMarkup=body('vcCreateRowHtml','bindCreateRows');
const newVariableRow=new Function('esc',newVariableMarkup+';return vcCreateRowHtml;')(String);
assert(newVariableRow("speed",["整数","浮点数"]).includes('data-allowed="整数,浮点数"'));
assert(!newVariableRow("speed",[]).includes('<button'));
assert(text.includes('variable.power_hold=fields.hold.checked') && text.includes('note:fields.note.value'));
assert(text.includes('type="radio" name="type"') && !text.includes('class="vc-type"'));
const floatFields=body('floatFormatFields','ensureLabelNumericDefaults');
assert(text.includes('h += floatFormatFields(c,true,disAttr)'));
const numberPanel=new Function('c','on','disAttr',floatFields+'let h="",otype="number";'+
  text.slice(text.indexOf('      if(otype === "number"){'),text.indexOf('      // 类型匹配检查（常量'))+';return h;');
function precisionInput(c,on=true){
  const html=numberPanel(c,on,v=>v?'':'disabled');
  return html.match(/<input [^>]*data-prop="maxSignificantDigits"[^>]*>/)?.[0];
}
assert(precisionInput({}).includes('value="0"'));
assert(precisionInput({maxSignificantDigits:16}).includes('value="16"'));
assert(!precisionInput({naturalDecimal:false,maxSignificantDigits:6}));
const digitsPanel=(options,on=true)=>numberPanel(options,on,v=>v?'':'disabled');
const autoDigits=digitsPanel({});
const fixedDigits=digitsPanel({naturalDecimal:false});
assert(!autoDigits.includes('data-prop="minIntegerDigits"'));
assert(/固定小数位数.*data-prop="decimals" value="-1"[^>]*disabled/.test(autoDigits));
assert(/最小整数位数.*data-prop="minIntegerDigits" value="1" min="1" max="16"/.test(fixedDigits));
assert(/固定小数位数.*data-prop="decimals" value="2" min="0" max="6"/.test(fixedDigits));
assert(!/data-prop="(decimals|minIntegerDigits)"[^>]*disabled/.test(fixedDigits));
assert(/data-prop="minIntegerDigits"[^>]*disabled/.test(digitsPanel({naturalDecimal:false},false)));
assert(!digitsPanel({numberFormat:1}).includes('data-prop="minIntegerDigits"'));
assert(precisionInput({},false).includes('disabled'));
assert(!precisionInput({numberFormat:0}));
const wirePrecision=new Function('$$','cc','write','renderCanvas','render',
  text.slice(text.indexOf('    $$("[data-prop]").forEach(el=>{'),text.indexOf('    // ---- 自定义色板交互')));
const precisionLabel={kind:'标签',maxSignificantDigits:0};
const maxInput={type:'number',tagName:'INPUT',dataset:{prop:'maxSignificantDigits'},value:'16',validity:{valid:true},reportValidity(){}};
const toggle={type:'checkbox',tagName:'INPUT',dataset:{prop:'naturalDecimal'},checked:false};
const minInput={...maxInput,dataset:{prop:'minIntegerDigits'},validity:{valid:true},value:'3'};
const fractionInput={...maxInput,dataset:{prop:'decimals'},validity:{valid:true},value:'6'};
wirePrecision(()=>[maxInput,minInput,fractionInput,toggle],()=>precisionLabel,(k,v)=>precisionLabel[k]=v,()=>{},()=>{});
maxInput.onchange();
assert.strictEqual(precisionLabel.maxSignificantDigits,16);
maxInput.value='17';maxInput.validity.valid=false;maxInput.onchange();maxInput.onblur();
assert.strictEqual(precisionLabel.maxSignificantDigits,16);
toggle.onchange();
assert.strictEqual(precisionLabel.maxSignificantDigits,0);
minInput.onchange();fractionInput.onchange();
assert.strictEqual(precisionLabel.minIntegerDigits,3);
assert.strictEqual(precisionLabel.decimals,6);
minInput.value='0';minInput.validity.valid=false;minInput.onchange();minInput.onblur();
assert.strictEqual(precisionLabel.minIntegerDigits,3);
toggle.checked=true;toggle.onchange();
assert(/data-prop="decimals" value="-1"[^>]*disabled/.test(digitsPanel(precisionLabel)));
assert.strictEqual(precisionLabel.maxSignificantDigits,0);
assert.strictEqual(precisionLabel.decimals,6);
assert(/data-prop="decimals" value="6"/.test(digitsPanel({...precisionLabel,naturalDecimal:false})));
const defaultsTest=new Function('setProp','curWin','selected',text.slice(text.indexOf('  function ensureLabelNumericDefaults('),text.indexOf('  const outOf ='))+';return ensureLabelNumericDefaults;');
const writes=[];const setDefault=(w,c,k,v)=>writes.push([k,v]);
defaultsTest(setDefault,'W','label')({kind:'标签'});
assert.deepStrictEqual(writes,[['numberFormat',3],['naturalDecimal',true],['minIntegerDigits',1],['maxSignificantDigits',0],['decimals',2]]);
writes.length=0;
defaultsTest(setDefault,'W','label')({kind:'标签',numberFormat:1,naturalDecimal:false,minIntegerDigits:1,maxSignificantDigits:0,decimals:2});
assert.equal(writes.length,0);
const syncUI = new Function('esc', text.slice(text.indexOf('  const syncStates ='), text.indexOf('  async function importMcpSections('))
  + ';return {renderSyncRows,selectedSyncRows};')(s => String(s).replaceAll('<','&lt;'));
const rowA = {id:'unchanged-choice', path:['control','A','B','openWindow'], title:'开窗', state:'mcp',
  json:null, mcp:'<新窗口>', can_import:true, can_export:true};
const rowB = {id:'second-row', path:['variable','计数','type'], title:'变量类型', state:'blocked',
  json:'整数', mcp:'字符串', can_import:false, can_export:false};
const importCheck = {checked:true}, exportCheck = {checked:true, getAttribute:()=>'0'};
const container = {querySelectorAll:selector => selector === '.mcp-sync-row'
  ? [{querySelectorAll:() => [importCheck,exportCheck]}] : [exportCheck]};
syncUI.renderSyncRows(container, [rowA,rowB]);
assert(container.innerHTML.includes('A / B / 开窗') && container.innerHTML.includes('&lt;新窗口>'));
assert(!container.innerHTML.includes('data-mcp-import="1"') && !container.innerHTML.includes('data-mcp-export="1"'));
exportCheck.onchange();
assert(!importCheck.checked);
assert.deepStrictEqual(syncUI.selectedSyncRows(container,[rowA,rowB],'export'), ['unchanged-choice']);
const layout = [
  {id:'position', path:['control','A','B','rect'], title:'位置与尺寸', compact:true, can_import:true, json:[0,0,1,1], mcp:[1,2,3,4]},
  {id:'color', path:['control','A','B','fill'], title:'填充', compact:true, can_import:true, json:null, mcp:[0,0,0]},
];
const layoutCheck = {getAttribute:()=>'1,2'};
const layoutContainer = {querySelectorAll:selector => selector === '[data-mcp-import]:checked' ? [layoutCheck] : []};
syncUI.renderSyncRows(layoutContainer, [rowA,...layout]);
assert.equal((layoutContainer.innerHTML.match(/界面与布局 同步到 JSON/g) || []).length, 1);
assert(layoutContainer.innerHTML.includes('data-mcp-import="1,2"'));
assert(layoutContainer.innerHTML.includes('<summary>位置与尺寸、填充</summary>'));
assert.deepStrictEqual(syncUI.selectedSyncRows(layoutContainer,[rowA,...layout],'import'), ['position','color']);
const structural = [
  {id:'add', path:['window','新窗口','windowObject'], title:'窗口', structure:'add', can_import:true,
    json:null, mcp:{controls:[{name:'矩形'}]}},
  {id:'remove', path:['control','A','B','controlObject'], title:'构件', structure:'remove', can_import:true,
    json:true, mcp:null},
  {id:'range', path:['control','A','输入框','inputRange'], title:'输入范围', can_import:true,
    json:{minValue:0,maxValue:2}, mcp:{minValue:-1,maxValue:3}},
];
syncUI.renderSyncRows(layoutContainer, structural);
assert(layoutContainer.innerHTML.includes('添加到 JSON') && layoutContainer.innerHTML.includes('窗口，1 个构件'));
assert(layoutContainer.innerHTML.includes('从 JSON 删除') && layoutContainer.innerHTML.includes('MCP 已删除'));
assert(layoutContainer.innerHTML.includes('下限 -1 · 上限 3'));
const {incrementalEffects, exportEffectsHTML} = new Function('esc', text.slice(text.indexOf('  function incrementalEffects('),
  text.indexOf('  async function openExportDialog(')) + ';return {incrementalEffects,exportEffectsHTML};')(s => String(s).replaceAll('<','&lt;'));
assert(container.innerHTML.includes('仅显示差异'));
assert.equal(incrementalEffects({}, [], [rowA], []).remove.length, 0);
assert.equal(incrementalEffects({}, [], [{...rowA,auto_export:true}], []).remove.length, 1);
const effects = incrementalEffects({controls:{only_json:[{window:'A',control:'新标签'}],only_mcp:[{window:'A',control:'原标签'}],
  types:{mcp:{A:{原标签:'标签'}},json:{A:{新标签:'标签'}}}}},
  [{path:['A','标签','B','静态文字'], before:'旧文字', after:'新文字'},
   {path:['A','标签','B','位置与尺寸'], before:[1,2,3,4], after:[2,3,3,4]},
   {path:['A','标签','B','使能表达式'], before:null, after:''},
   {path:['A','标签','新标签','静态文字'], before:null, after:'新标签内容'}], [rowA], [rowA.id]);
assert.deepStrictEqual(Object.values(effects).map(items => items.length), [2,1,1,0]);
const preview = exportEffectsHTML(effects);
for (const s of ['将删除的对象或减少的功能','将修改的内容','将新增的内容','当前 MCP','更新后','&lt;新窗口>','在 MCP 中删除构件','A / 标签 / 原标签',
  'A / 标签 / B','修改静态文字、位置与尺寸','A / 标签 / 新标签','在 MCP 中新增构件']) assert(preview.includes(s),s);
for (const s of ['上次导出 JSON','旧文字','新文字','使能表达式','新标签内容']) assert(!preview.includes(s),s);
const index = fs.readFileSync(path.join(__dirname,'../editor/static/index.html'),'utf8');
assert(!index.includes('btn-mcp-diff'));
for (const id of ['wl-open', 'btn-project']) assert.equal(index.split(`id="${id}"`).length,2);
for (const old of ['wl-import', 'btn-import-mcp', 'data-trigger="btn-project"']) assert(!index.includes(old));
assert(text.includes('api("/api/pick_json",{select_only:true})') && !text.includes('mcp_only'));
assert(text.includes('if (projectOpened && p.auto_mcp_pending) openMcpSyncDialog(p.open_id, {automatic:true})'));
assert(text.includes('openMcpSyncDialog(openId)') && index.includes('id="btn-check-mcp"'));
assert(!text.includes('p.imported_mcp'));
assert(text.includes('if(onlyPending && !noMcp && response.json_pending)'));
assert(text.includes('showPendingExport(openId);') && text.includes('previewOnly || d.has_mcp===false'));
assert(text.includes('稍后处理') && text.includes('JSON 待导出差异'));
assert(!text.includes('mcgs-checked-project-open'));
const bulkSyncSection = new Function('esc','exportValue',text.slice(text.indexOf('  function unsupportedSummary('),
  text.indexOf('  async function openMcpSyncDialog(')) + ';return bulkSyncSection;')(String,String);
const bulkWindows = bulkSyncSection('windows','用户窗口',structural,['窗口 / 原生窗口']);
assert(bulkWindows.includes('<label><input type="checkbox" data-sync-section="windows"><strong>用户窗口</strong></label>') &&
       bulkWindows.includes('将从 JSON 删除') && bulkWindows.includes('只读差异'));
const placeholders = bulkSyncSection('windows','用户窗口',[],[],[{name:'主页',controls:[{name:'控件4',parents:['控件33']}]}]);
assert(placeholders.includes('不支持的构件') && placeholders.includes('1 个 · 1 个窗口') &&
       placeholders.includes('主页') && placeholders.includes('所属组合：控件33'));
assert(!placeholders.includes('主页 /') && placeholders.includes('<details class="bulk-sync-unsupported">'));
assert(placeholders.includes('<section class="unsupported-window">') && placeholders.match(/<details\b/g).length===1);
assert(!placeholders.includes('data-sync-section'));
const mixed = bulkSyncSection('windows','用户窗口',structural,['窗口 / 原生窗口'],
  [{name:'主页',controls:[{name:'控件4',parents:[]}]}]);
assert(mixed.includes('data-sync-section="windows"') && mixed.indexOf('只读差异') < mixed.indexOf('bulk-sync-unsupported'));
const placeholderHelpers = new Function('supportedCanvasKinds',
  body('isUnsupportedControl','ctlStyle') + ';return {controlDisplayName,unsupportedControlRows};')(new Set(['标签']));
const original = {kind:'外挂构件',name:'控件4'};
assert.equal(placeholderHelpers.controlDisplayName(original),'不支持的构件');
assert.equal(original.name,'控件4');
assert.deepStrictEqual(placeholderHelpers.unsupportedControlRows([{name:'主页',controls:[
  {kind:'标签',name:'文字'},{kind:'type_503a',name:'控件33',nativeChildren:[original]},
]}]),[{name:'主页',controls:[{name:'控件4',parents:['控件33']}]}]);
const checkRows = new Function('esc',body('checkRows','showCheckResult') + ';return checkRows;')(String);
for (const [kind,label] of [['normal','正常'],['suggestion','建议'],['warning','提醒'],['error','错误']]) {
  const row = checkRows(kind,['检查内容']);
  assert(row.includes('check-row--'+kind) && row.includes(label));
}
const geometry = bulkSyncSection('windows','用户窗口',[{can_import:true,compact:true,
  path:['control','A','浏览','rect'],kind:'存盘浏览',title:'位置与尺寸',json:[10,20,30,40],mcp:[11,21,30,40]}]);
assert(geometry.includes('A / 存盘浏览 / 浏览') && geometry.includes('位置与尺寸修改'));
assert(!geometry.includes('10,20') && !geometry.includes('11,21'));
const layerNames = Array.from({length:163}, (_, index) => '控件'+index);
const layer = bulkSyncSection('windows','用户窗口',[{can_import:true,path:['window','A02_总览画面2','controlOrder'],
  title:'构件层级',order_summary:'控件162 置底',json:layerNames,mcp:[layerNames.at(-1),...layerNames.slice(0,-1)]}]);
assert(layer.includes('A02_总览画面2') && layer.includes('控件162 置底') && !layer.includes('控件161'));
const layerExport = incrementalEffects({controls:{},windows:{}}, [], [{can_export:true,state:'json',
  path:['window','A02_总览画面2','controlOrder'],order_summary:'控件162 置底'}], []);
assert.deepStrictEqual(layerExport.change,[{path:['A02_总览画面2'],detail:'控件162 置底'}]);
const bulkVars = bulkSyncSection('variables','实时数据库',[{can_import:true,path:['variable','JSON独有','variable'],operation:'remove',json:true,mcp:null}]);
assert(bulkVars.includes('<label><input type="checkbox" data-sync-section="variables"><strong>实时数据库</strong></label>') &&
       bulkVars.includes('将从 JSON 删除') && bulkVars.includes('JSON独有'));
const readOnly = bulkSyncSection('windows','用户窗口',[],['窗口 / 原生窗口']);
assert(readOnly.includes('<strong>用户窗口</strong>') && !readOnly.includes('type="checkbox"'));
console.log(JSON.stringify({ok:true,state_cases:10,complex_expression_cases:5,invalid_expression_cases:3,
  separate_combo_previews:true,mcp_choices_verified:true}));
