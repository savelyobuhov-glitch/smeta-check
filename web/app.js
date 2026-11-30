const $= id=>document.getElementById(id);
const state={data:null, page:0, view:'compare'};
const statusLabel={match:'Совпало',delta:'Расхождение',project:'Найти в смете',estimate:'Из сметы без пары',confirm:'Уточнить привязку'};
const order={delta:0,project:1,confirm:2,match:3,estimate:4};
const sizes={report:40};
const format=new Intl.NumberFormat('ru-RU',{maximumFractionDigits:4});
const currency=new Intl.NumberFormat('ru-RU',{maximumFractionDigits:2});
const dateFormat=new Intl.DateTimeFormat('ru-RU',{day:'numeric',month:'long',year:'numeric'});
const n=v=>v==null?'—':format.format(v);
const money=v=>v==null?'—':currency.format(v);
const url=(id,tail='')=>'/api/checks/'+id+tail;
const endpoint=(tail='')=>url(state.data.meta.id,tail);

function node(tag, value, klass){
  const el=document.createElement(tag);
  if(value!=null) el.textContent=value;
  if(klass) el.className=klass;
  return el;
}
function link(caption,href,external=false){
  const el=node('a',caption); el.href=href;
  if(external){el.target='_blank';el.rel='noopener'}
  return el;
}
function button(caption, action){
  const el=node('button',caption);el.type='button';el.addEventListener('click',action);return el;
}
function message(id,text,isError=false){
  const el=$(id);el.textContent=text;el.classList.toggle('error',isError);
}
async function api(path, method='GET', body){
  const json=body!==undefined && !(body instanceof Blob);
  const headers=method==='GET'?{}:{'X-Smeta-Request':'1'};
  if(json) headers['Content-Type']='application/json';
  const response=await fetch(path,{method,headers,body:json?JSON.stringify(body):body});
  const value=await response.json();
  if(!response.ok) throw new Error(value.error||'Не удалось выполнить запрос.');
  return value;
}
for(const role of ['estimate','project']){
  const input=$(role), drop=$('drop-'+role);
  const changed=()=> {
    drop.classList.toggle('selected',!!input.files[0]);
    drop.querySelector('.filename').textContent=input.files[0]?.name||'Выбрать или перетащить файл';
  };
  input.addEventListener('change',changed);
  drop.addEventListener('dragover',event=>{event.preventDefault();drop.classList.add('drag')});
  drop.addEventListener('dragleave',()=>drop.classList.remove('drag'));
  drop.addEventListener('drop',event=>{
    event.preventDefault();drop.classList.remove('drag');
    if(!event.dataTransfer.files.length) return;
    const files=new DataTransfer();files.items.add(event.dataTransfer.files[0]);input.files=files.files;changed();
  });
}
async function history(){
  const checks=await api('/api/checks');
  const list=$('history');list.replaceChildren();
  if(!checks.length){list.append(node('p','Проверок пока нет'));return}
  for(const ch of checks){
    const card=button(ch.name,()=>openCheck(ch.id).catch(failure));
    card.className='historyItem'+(state.data?.meta.id===ch.id?' active':'');
    card.append(node('small',dateFormat.format(new Date(ch.date))));
    list.append(card);
  }
}
function failure(error){$('fatal').hidden=false;message('fatal',error.message,true)}
function home(){
  state.data=null;state.page=0;state.view='compare';
  $('home').hidden=false;$('report').hidden=true;$('fatal').hidden=true;
  window.history.replaceState({},'','/');
  history().catch(failure);
}
$('new').addEventListener('click',()=>{home();$('title').focus()});
$('upload').addEventListener('submit',async event=>{
  event.preventDefault();
  const submit=event.submitter;
  const files=Object.fromEntries(['estimate','project'].map(k=>[k,$(k).files[0]]));
  if(Object.values(files).some(f=>!f||f.size>100*1024*1024)){
    message('upload-state','Выбери оба файла размером до 100 МБ каждый.',true);return;
  }
  submit.disabled=true;
  try{
    message('upload-state','Загружаю файлы в локальную проверку…');
    const name=$('title').value.trim()||files.project.name.replace(/\.[^.]+$/,'');
    const check=await api('/api/checks','POST',{name});
    // The local history manifest is updated after each upload.
    for(const [kind,file] of Object.entries(files)){
      await api(url(check.id,'/'+kind+'?name='+encodeURIComponent(file.name)),'PUT',file);
    }
    message('upload-state','Читаю смету и проект. Большой комплект займёт больше времени…');
    const started=await api(url(check.id,'/run?async=1'),'POST',{});
    if(started.state==='running') await trackJob(check.id);
    await openCheck(check.id);
    event.target.reset();
    for (const role of ['estimate','project']) $(role).dispatchEvent(new Event('change'));
    message('upload-state','');
  }catch(error){message('upload-state',error.message,true)}
  finally{submit.disabled=false}
});
async function trackJob(id){
  for(;;){
    const job=await api(url(id,'/progress'));
    if(job.state==='done') return;
    if(job.state!=='running') throw new Error(job.message||'Проверка прервалась. Запусти её ещё раз.');
    message('upload-state',job.message);
    await new Promise(resolve=>setTimeout(resolve,700));
  }
}
async function openCheck(id,keepView=false){
  const data=await api(url(id));
  state.data=data;state.page=0;
  if(!keepView){
    state.view=data.project.length?'compare':'projectRows';
    $('status').value='focus';$('search').value='';
    resetEntry();
  }
  $('fatal').hidden=true;$('home').hidden=true;$('report').hidden=false;
  $('reportName').textContent=data.meta.name;
  $('reportDate').textContent=dateFormat.format(new Date(data.meta.date));
  $('download').href=endpoint('/xlsx');
  $('sourceFiles').replaceChildren(...Object.entries(data.meta.files).map(([kind,file])=>
    node('span',(kind==='estimate'?'Смета · ':'Проект · ')+file.name,'fileChip')));
  $('pdfTools').hidden=!data.meta.pages;
  $('pageLabel').hidden=!data.meta.pages;
  $('pdfPage').max=data.meta.pages||1;
  $('entry').elements.page.max=data.meta.pages||1;
  $('pageText').hidden=true;
  $('cloudRows').hidden=true;
  updatePageLink();
  $('sections').querySelector('[data-view=rooms]').hidden=!data.rooms&&!data.project.some(r=>r.room);
  $('notice').hidden=!!data.project.length && !data.meta.profile;
  message('notice',data.meta.profile
    ?'Распознана проверенная редакция «Антоновского». Поэтажная ведомость загружена из ранее сверенных листов АС. Остальные позиции сметы доступны в фильтре «Из сметы без пары».'
    :'PDF открыт для просмотра. Добавь проверенные объёмы со страницы или загрузи ведомость XLSX / CSV, чтобы начать сравнение.');
  renderCoverage(data.meta.extraction);
  renderStats();
  showView(state.view);
  window.history.replaceState({},'','/?check='+id);
  await history();
}
function renderCoverage(coverage){
  $('coverage').hidden=!coverage;
  if(!coverage) return;
  const labels={native:'Таблицы из текста',ocr:'Таблицы из OCR',duplicates:'Повторные таблицы',
    withoutTables:'Объёмы в поддерживаемом формате не найдены',unprocessed:'Не обработаны'};
  $('coverageList').replaceChildren(...Object.entries(labels).filter(([key])=>coverage[key].length).map(([key,label])=>{
    const line=node('li',label+' · ');
    coverage[key].forEach((page,index)=>{
      if(index) line.append(', ');
      line.append(link(page,endpoint('/pdf#page='+page),true));
    });
    return line;
  }));
}
function renderStats(){
  const counted={};let amount=0,priced=0;
  for(const item of state.data.rows){
    const status=item.preliminary&&item.status==='delta'?'ocrDelta':item.status;
    counted[status]=(counted[status]||0)+1;
    if(item.status==='delta'&&!item.preliminary&&item.amount!==null){amount+=item.amount;priced++}
  }
  const cards=[[counted.match||0,'Совпало по объёму'],[counted.delta||0,'Есть разница объёмов'],
    [(counted.project||0)+(counted.confirm||0)+(counted.ocrDelta||0),'Проверить привязку или OCR'],
    [priced?money(amount)+' ₽':'—','Расчётная разница по сопоставленным строкам']];
  $('stats').replaceChildren(...cards.map(([v,label],i)=>{
    const card=node('div',null,'stat'+(i===3?' money':''));
    card.append(node('strong',v),node('span',label));return card;
  }));
}
function sourceLine(s){
  const caption=s.source+(s.room?' · пом. '+s.room:'')+(s.page?' · PDF '+s.page:'');
  return s.page&&state.data.meta.pages?link(caption,endpoint('/pdf#page='+s.page),true):node('span',caption);
}
function positionLinks(positions){
  const list=node('div',null,'src sourceList');
  for(const position of positions){
    list.append(link('Поз. '+position.pos+' · '+position.ref,endpoint('/position?ref='+encodeURIComponent(position.ref)),true));
  }
  return list;
}
function sourceLinks(sources){
  const list=node('div',null,'src sourceList');
  for(const source of sources) list.append(sourceLine(source));
  return list;
}
function tableEntry(item){
  const tr=node('tr');const work=node('td',item.name);
  if(item.positions.length) work.append(positionLinks(item.positions));
  if(item.sources.length) work.append(sourceLinks(item.sources));
  if(item.preliminary) work.append(node('span','OCR · сверь цифры с листом','ocrFlag'));
  if(item.floorDelta&&!item.delta) work.append(node('div','Расхождение по этажам. Общий объём совпал.','src'));
  if(item.note)work.append(node('div',item.note,'src'));
  const status=node('td');status.append(node('span',statusLabel[item.status],'badge '+item.status));
  tr.append(work,node('td',item.unit),node('td',n(item.project),'num'),node('td',n(item.estimate),'num'),
    node('td',n(item.delta),'num'),node('td',money(item.amount),'num'),status);
  if(item.rate!=null) tr.children[5].title='Цена по ЛСР: '+money(item.rate)+' ₽/'+item.unit;
  return tr;
}
function renderCompare(){
  const text=$('search').value.toLowerCase().trim();
  const filter=$('status').value;
  const source=state.data.rows.filter(item=>{
    const hits=!text||[item.name,item.group,...item.positions.flatMap(p=>[p.pos,p.code])].some(s=>String(s||'').toLowerCase().includes(text));
    return hits&&(filter==='all'||(filter==='focus'?item.status!=='estimate':item.status===filter));
  }).sort((a,b)=>order[a.status]-order[b.status]);
  const rows=$('comparisons'),pager=$('pager');rows.replaceChildren();pager.replaceChildren();
  if(!source.length){
    const td=node('td','Нет строк для выбранного фильтра.','empty');td.colSpan=7;
    const tr=node('tr');tr.append(td);rows.append(tr);return;
  }
  const limit=sizes.report, begin=state.page*limit;
  for(const item of source.slice(begin,begin+limit)) rows.append(tableEntry(item));
  const previous=button('Назад',()=>{state.page--;renderCompare()});previous.disabled=!state.page;
  const next=button('Далее',()=>{state.page++;renderCompare()});next.disabled=begin+limit>=source.length;
  pager.append(node('span',`${begin+1}–${Math.min(begin+limit,source.length)} из ${source.length}`),previous,next);
}
function flatTable(headers,rows){
  if(!rows.length)return node('p','В ведомости нет строк для этого раздела.','empty');
  const table=node('table'),head=node('thead'),tr=node('tr'),body=node('tbody');
  for(const h of headers)tr.append(node('th',h));
  head.append(tr);table.append(head,body);
  for(const row of rows){
    const line=node('tr');
    for(const value of row){
      const cell=node('td');cell.append(value instanceof Node?value:typeof value==='number'?n(value):value??'—');line.append(cell);
    }
    body.append(line);
  }
  return table;
}
function renderFloors(){
  const collator=new Intl.Collator('ru',{numeric:true});
  const rows=state.data.rows.flatMap(r=>{
    const estimate=r.estimateFloors||{};
    const floors=[...new Set([...Object.keys(r.floors),...Object.keys(estimate)])];
    return floors.map(f=>{
      const project=r.floors[f]??null, estimated=estimate[f]??null;
      const sources=r.sources.filter(s=>!s.floor||s.floor===f);
      const positions=r.positions.filter(p=>!p.floor||p.floor===f);
      const title=node('span',r.name);
      if(r.preliminary) title.append(node('span','OCR · сверь с листом','ocrFlag'));
      return [f,title,r.unit,project,estimated,project!=null&&estimated!=null?project-estimated:null,
        sourceLinks(sources),positionLinks(positions)];
    });
  }).sort((a,b)=>collator.compare(a[0],b[0]));
  $('floorData').replaceChildren(flatTable(['Этаж','Работа','Ед.','Проект','Смета','Разница','Лист проекта','Позиция ЛСР'],rows));
}
function renderRooms(){
  const select=$('roomFloor'), prev=select.value;
  const items=state.data.rooms||[];
  if(!state.data.rooms){
    const values=state.data.project.filter(r=>r.room);
    const floors=[...new Set(values.map(r=>r.floor).filter(Boolean))];
    select.replaceChildren(node('option','Все этажи'));
    select.options[0].value='';
    for(const f of floors)select.append(node('option',f));
    if(floors.includes(prev))select.value=prev;
    $('rooms').querySelector('.toolbar p').textContent='Строки проектной ведомости с указанным помещением.';
    $('roomData').replaceChildren(flatTable(['Помещение','Этаж','Работа','Ед.','Объём','Источник'],values
      .filter(r=>!select.value||r.floor===select.value).map(r=>[r.room,r.floor,r.name,r.unit,r.qty,sourceLine(r)])));
    return;
  }
  $('rooms').querySelector('.toolbar p').textContent='Ведомости отделки АС, листы 18–23.';
  const floors=[...new Set(items.map(r=>r[0]))];
  select.replaceChildren(node('option','Все этажи'));
  select.options[0].value='';
  for(const f of floors)select.append(node('option',f));
  if(floors.includes(prev))select.value=prev;
  const rows=items.filter(r=>!select.value||r[0]===select.value).map(r=>[r[2],r[0],r[1],r[3],
    r[4],r[5],r[6],r[8],(r[10]||0)+(r[12]||0),r[13],r[14]]);
  $('roomData').replaceChildren(flatTable(['Помещение','Этаж','№','Лист','Кирпич, м²','ГВЛ, м²','Отделка стен','Покрытие пола','Пол, м²','Потолок','Потолок, м²'],rows));
}
$('roomFloor').addEventListener('change',renderRooms);
function resetEntry(){
  $('entry').reset();$('entry').elements.index.value='';$('entrySave').textContent='Добавить строку';$('entryCancel').hidden=true;
  message('editState','');
}
function renderProject(){
  const source=state.data.project;
  $('lineCount').textContent=source.length?'Строк в ведомости: '+source.length:'Здесь будут объёмы, привязанные к листам проекта.';
  const tbody=$('projectData');tbody.replaceChildren();
  for(const [index,item] of source.entries()){
    const tr=node('tr'), sourceCell=node('td'), action=node('td');
    sourceCell.append(sourceLine(item));
    action.append(button('Изменить',()=>{
      const form=$('entry');
      for(const [key,value] of Object.entries({...item,index,positions:(item.ids||[]).join(', ')})){
        if(form.elements.namedItem(key))form.elements.namedItem(key).value=value??'';
      }
      $('entrySave').textContent='Сохранить';$('entryCancel').hidden=false;
      form.elements.name.focus();
    }));
    action.append(button('Удалить',async()=>{
      if(!window.confirm('Удалить строку «'+item.name+'» из этой проверки?'))return;
      try{await api(endpoint('/delete'),'POST',{index});resetEntry();await openCheck(state.data.meta.id,true)}
      catch(error){message('editState',error.message,true)}
    }));
    tr.append(node('td',item.name),node('td',n(item.qty)+' '+item.unit),node('td',[item.floor,item.room].filter(Boolean).join(' / ')||'—'),
      sourceCell,node('td',(item.ids||[]).join(', ')||'—'),action);tbody.append(tr);
  }
}
$('entryCancel').addEventListener('click',resetEntry);
$('entry').addEventListener('submit',async event=>{
  event.preventDefault();const form=event.target;
  const entry=Object.fromEntries(new FormData(form));
  if(entry.index==='') delete entry.index; else entry.index=Number(entry.index);
  if(entry.index!==undefined&&state.data.project[entry.index]?.note) entry.note=state.data.project[entry.index].note;
  const previous=entry.index===undefined?'Добавлена строка.':'Строка обновлена.';
  event.submitter.disabled=true;
  try{
    await api(endpoint('/rows'),'POST',entry);
    resetEntry();await openCheck(state.data.meta.id,true);
    message('editState',previous);
  }catch(error){message('editState',error.message,true)}
  finally{event.submitter.disabled=false}
});
$('append').addEventListener('change',async event=>{
  const file=event.target.files[0];if(!file)return;
  try{
    message('editState','Читаю ведомость…');
    await api(endpoint('/import?name='+encodeURIComponent(file.name)),'POST',file);
    await openCheck(state.data.meta.id,true);message('editState','Строки добавлены. Сверка обновлена.');
  }catch(error){message('editState',error.message,true)}
  finally{event.target.value=''}
});
function updatePageLink(){
  if(!state.data?.meta.pages)return;
  const page=Math.max(1,Math.min(Number($('pdfPage').value)||1,state.data.meta.pages));
  $('openPage').href=endpoint('/pdf#page='+page);
}
$('pdfPage').addEventListener('input',updatePageLink);
async function readPage(event,action){
  event.currentTarget.disabled=true;
  const control=event.currentTarget;
  try{
    const page=$('pdfPage').value;
    message('editState',action==='ocr'?'Распознаю страницу на этом Mac…':'Читаю текст страницы…');
    const value=await api(endpoint('/'+action+'?n='+encodeURIComponent(page)));
    $('pageText').hidden=false;
    $('pageText').value=value.text||'Текстовый слой не найден. Открой страницу PDF и внеси объём из чертежа.';
    $('entry').elements.page.value=page;
    message('editState',action==='ocr'?'Сверь распознанные числа с чертежом перед внесением.':'');
  }catch(error){message('editState',error.message,true)}
  finally{control.disabled=false}
}
$('readPage').addEventListener('click',event=>readPage(event,'page'));
$('ocrPage').addEventListener('click',event=>readPage(event,'ocr'));
async function showCloud(event,run){
  const control=event.currentTarget;
  control.disabled=true;
  try{
    const page=$('pdfPage').value;
    const path=endpoint('/cloudflare?n='+encodeURIComponent(page));
    if(run) message('editState','Cloudflare AI читает таблицу на странице '+page+'…');
    const result=run?await api(path,'POST',{format:$('cloudFormat').value}):await api(path);
    const panel=$('cloudRows');panel.hidden=false;
    const source=link('Страница '+page+' исходного PDF',endpoint('/pdf#page='+page),true);
    if(!result.rows?.length){
      panel.replaceChildren(node('p',result.model?'Модель не вернула читаемых строк.':'Для страницы пока нет сохранённого результата.'),source);
    }else{
      const finish=result.format==='finish';
      const headers=finish?['Пом.','Подготовка стен, первое число, м²','Второе число, м²','Пол, м²','Потолок, м²']:
        ['Пом.','Этаж','Работа','Ед.','Объём'];
      const keys=finish?['room','wall_first','wall_second','floor_area','ceiling_area']:['room','floor','work','unit','qty'];
      panel.replaceChildren(source,flatTable(headers,result.rows.map(r=>keys.map(k=>r[k]))));
    }
    const error=result.segments?.find(s=>s.error)?.error;
    message('editState',error||(result.model?'Результат Cloudflare AI. Проверь цифры по листу.':''),!!error);
  }catch(error){message('editState',error.message,true)}
  finally{control.disabled=false}
}
$('cloudPage').addEventListener('click',event=>showCloud(event,true));
$('cloudSaved').addEventListener('click',event=>showCloud(event,false));
function showView(view){
  state.view=view;
  for(const b of $('sections').querySelectorAll('button')){
    const active=b.dataset.view===view;$(b.dataset.view).hidden=!active;
    b.classList.toggle('active',active);b.setAttribute('aria-pressed',String(active));
  }
  ({compare:renderCompare,floors:renderFloors,projectRows:renderProject,rooms:renderRooms})[view]();
}
$('sections').addEventListener('click',event=>{const view=event.target.dataset.view;if(view)showView(view)});
$('status').replaceChildren(...Object.entries({focus:'Строки проекта',all:'Все строки',...statusLabel}).map(([k,v])=>{
  const option=node('option',v);option.value=k;return option;
}));
for(const id of ['search','status']) $(id).addEventListener(id==='search'?'input':'change',()=>{state.page=0;renderCompare()});
const initialParams=new URLSearchParams(location.search);
const initial=initialParams.get('check');
if(initial){
  openCheck(initial).then(()=>{
    const page=Number(initialParams.get('cloud'));
    if(!Number.isInteger(page)||page<1||page>state.data.meta.pages)return;
    showView('projectRows');
    $('pdfTools').open=true;
    $('pdfPage').value=page;
    updatePageLink();
    window.history.replaceState({},'','/?check='+initial+'&cloud='+page);
    $('cloudSaved').click();
  }).catch(failure);
}else history().catch(failure);
