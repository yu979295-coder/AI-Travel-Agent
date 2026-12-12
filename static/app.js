/* global Vue */
'use strict';

const { createApp, h, markRaw, nextTick } = Vue;
const glyphs = {
  mountain: ['M2 18 9 6l4 7 3-5 6 10H2Z', 'm6 5 3-3 3 3M3 21h18'],
  chat: ['M20 11a8 8 0 0 1-8 8H7l-4 3 1-6a8 8 0 1 1 16-5Z','M8 10h8m-8 4h5'],
  info: ['M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0Z','M12 11v5m0-9v.2'],
  pin: ['M19 10c0 5-7 11-7 11S5 15 5 10a7 7 0 1 1 14 0Z','M14.3 10a2.3 2.3 0 1 1-4.6 0 2.3 2.3 0 0 1 4.6 0Z'],
  route: ['M6 4a2 2 0 1 1 0 4 2 2 0 0 1 0-4Zm12 12a2 2 0 1 1 0 4 2 2 0 0 1 0-4Z','M8 6h8a3 3 0 0 1 0 6H8a3 3 0 0 0 0 6h8'],
  arrow: ['M4 12h15m-6-6 6 6-6 6'],
  sliders: ['M4 6h7m4 0h5M4 12h2m4 0h10M4 18h11m4 0h1','M11 3v6m-5 0v6m9 0v6'],
  home: ['m3 11 9-8 9 8M5 10v10h14V10m-9 10v-7h4v7'],
  tune: ['M3 7h9m4 0h5M3 17h4m4 0h10','M12 4v6M7 14v6'],
  down: ['m5 8 7 7 7-7'],
  check: ['m5 12 5 5 9-10'],
  cloud: ['M7 18a5 5 0 0 1-1-9.9 6 6 0 0 1 11.5-1.5A5.7 5.7 0 0 1 18 18H7Z'],
  clock: ['M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z','M12 6v6l4 2'],
  map: ['m3 6 6-3 6 3 6-3v15l-6 3-6-3-6 3V6Zm6-3v15m6-12v15'],
  list: ['M7 5h13M7 12h13M7 19h13M3 5h.1M3 12h.1M3 19h.1'],
  bag: ['M6 8h12l2 12H4L6 8Z','M9 9V6a3 3 0 0 1 6 0v3'],
  alert: ['m12 3 10 17H2L12 3Z','M12 9v5m0 3v.2'],
  refresh: ['M20 7v5h-5M4 17v-5h5','M5 8a7.5 7.5 0 0 1 13-3l2 3M4 16l2 3a8 8 0 0 0 13-3'],
  close: ['M5 5l14 14M19 5 5 19'],
  download: ['M12 3v12m-5-5 5 5 5-5M4 17v4h16v-4'],
  food: ['M6 3v6m3-6v6m-6-6v6a3 3 0 0 0 6 0m-3 3v9m12 0V3c-3 1-4 5-4 8v2h4'],
  train: ['M5 5q0-2 2-2h10q2 0 2 2v11q0 2-2 2H7q-2 0-2-2V5Zm0 6h14M8 21l2-3m4 0 2 3']
};

const UiIcon = {
  props: { name: String, size: { type: Number, default: 18 } },
  render() {
    return h('svg', { class: 'icon', viewBox:'0 0 24 24', width:this.size, height:this.size, 'aria-hidden':true },
      (glyphs[this.name] || glyphs.pin).map(d => h('path', {d})));
  }
};

const RunSteps = {
  template:'#run-steps-template',
  props:{steps:{type:Array,required:true},active:Boolean},
  computed:{
    current(){return this.steps.find(step=>step.status==='running');},
    failed(){return this.steps.some(step=>step.status==='error');},
    notices(){return this.steps.filter(step=>step.status==='notice').length;}
  },
  methods:{
    label(status){return ({running:'进行中',done:'已完成',notice:'有提示',error:'未完成'})[status];},
    reveal(event){
      const log=event.target,history=log.closest('.chat-history');
      if(!history || this.active || !log.open)return;
      const box=log.getBoundingClientRect(),panel=history.getBoundingClientRect();
      const overflow=Math.min(box.bottom-panel.bottom,box.top-panel.top);
      if(overflow>0)history.scrollTop+=overflow;
    },
    duration(ms){
      if(!Number.isFinite(ms))return '';
      if(ms<1)return '不到 1 毫秒';
      return ms>=1000?(ms/1000).toFixed(1)+' 秒':Math.round(ms)+' 毫秒';
    }
  }
};

function coordinates(point) {
  return point && Number.isFinite(Number(point.lat)) && Number.isFinite(Number(point.lon)) && point.lat !== '' && point.lon !== '' && point.lat != null && point.lon != null;
}

function makeContours() {
  const contours=[];
  for (const [cx,cy,sx,sy,count] of [[-25,204,1.6,.72,16],[660,-18,1.9,1.08,13],[630,330,1.5,.75,8]]) {
    for(let level=0;level<count;level++) {
      const points=[];
      for(let step=0;step<=84;step++) {
        const angle=step*Math.PI/42;
        const r=(20+level*10)*(1+.12*Math.sin(3*angle+.6)+.055*Math.cos(7*angle+.4));
        const x=cx+Math.cos(angle)*r*sx, y=cy+Math.sin(angle)*r*sy;
        points.push((step?'L':'M')+x.toFixed(1)+' '+y.toFixed(1));
      }
      contours.push(points.join('')+'Z');
    }
  }
  return Object.freeze(contours);
}

const RouteMap = {
  template:'#map-template',
  props:{points:{type:Array,default:()=>[]},route:Boolean,focusId:String},emits:['pick'],
  data:()=>({width:720,resizeObserver:null,contours:makeContours(),zoom:1,panX:0,panY:0,drag:null}),
  mounted(){
    this.resizeObserver=markRaw(new ResizeObserver(entries=>{
      this.width=Math.max(320,Math.min(720,Math.round(entries[0].contentRect.width)));
    }));
    this.resizeObserver.observe(this.$el);
  },
  beforeUnmount(){this.resizeObserver?.disconnect();},
  methods:{
    changeZoom(factor){
      const next=Math.max(1,Math.min(5,this.zoom*factor));
      if(next===1){this.resetMap();return;}
      const chosen=this.projected.find(p=>p.id===this.focusId);
      const anchor=chosen || {x:this.width/2,y:146};
      const ratio=next/this.zoom;
      this.panX=(anchor.x-this.width/2)*(1-ratio)+this.panX*ratio;
      this.panY=(anchor.y-146)*(1-ratio)+this.panY*ratio;
      this.zoom=next;
    },
    resetMap(){this.zoom=1;this.panX=0;this.panY=0;},
    beginDrag(e){
      if(this.zoom===1 || e.button!==0 || e.target.closest('.map-point'))return;
      this.drag={x:e.clientX,y:e.clientY,panX:this.panX,panY:this.panY};
      e.currentTarget.setPointerCapture(e.pointerId);
    },
    moveDrag(e){
      if(!this.drag)return;
      const ratio=this.width/e.currentTarget.getBoundingClientRect().width;
      this.panX=Math.max(-this.width*this.zoom/2,Math.min(this.width*this.zoom/2,this.drag.panX+(e.clientX-this.drag.x)*ratio));
      this.panY=Math.max(-150*this.zoom,Math.min(150*this.zoom,this.drag.panY+(e.clientY-this.drag.y)*ratio));
    }
  },
  computed:{
    projected(){
      const points=this.points.filter(coordinates);
      if(!points.length)return [];
      const lat=points.map(p=>Number(p.lat)),lon=points.map(p=>Number(p.lon));
      const minLat=Math.min(...lat),maxLat=Math.max(...lat),minLon=Math.min(...lon),maxLon=Math.max(...lon);
      const midLat=(minLat+maxLat)/2,midLon=(minLon+maxLon)/2;
      const correction=Math.cos(midLat*Math.PI/180);
      const scale=Math.min((this.width-98)/Math.max(.01,(maxLon-minLon)*correction),202/Math.max(.01,maxLat-minLat));
      return points.map(p=>({...p,x:this.width/2+this.panX+(Number(p.lon)-midLon)*correction*scale*this.zoom,y:146+this.panY-(Number(p.lat)-midLat)*scale*this.zoom}));
    },
    pointsAttribute(){return this.projected.map(p=>p.x.toFixed(1)+','+p.y.toFixed(1)).join(' ');},
    axisLabel(){
      if(!this.projected.length)return '';
      const center=this.projected.reduce((s,p)=>[s[0]+Number(p.lat),s[1]+Number(p.lon)],[0,0]);
      return (center[0]/this.projected.length).toFixed(2)+'° N   /   '+(center[1]/this.projected.length).toFixed(2)+'° E';
    },
    markers(){
      const byId=new Map();
      for(const p of this.projected) if(!byId.has(p.id))byId.set(p.id,{...p});
      const unique=[...byId.values()];
      const prepared=unique.map(p=>({...p,label:false,textX:p.x+11,textY:p.y+3,anchor:'start'}));
      const occupied=prepared.map(p=>({x:p.x-8,y:p.y-8,w:16,h:16}));
      const order=[...prepared].sort((a,b)=>Number(b.id===this.focusId)-Number(a.id===this.focusId));
      for(const p of order) {
        const w=Math.min(177,Array.from(p.name).length*12+2);
        for(const [dx,dy,anchor] of [[12,4,'start'],[-12,4,'end'],[0,-13,'middle'],[0,22,'middle']]){
          const x=p.x+dx, y=p.y+dy;
          const rect={x:x-(anchor==='end'?w:anchor==='middle'?w/2:0),y:y-12,w,h:15};
          if(rect.x<4 || rect.x+w>this.width-4 || rect.y<4 || rect.y+rect.h>275)continue;
          if(occupied.some(r=>rect.x<r.x+r.w && rect.x+w>r.x && rect.y<r.y+r.h && rect.y+rect.h>r.y))continue;
          Object.assign(p,{label:true,textX:x,textY:y,anchor});occupied.push(rect);break;
        }
      }
      return prepared.sort((a,b)=>Number(a.id===this.focusId)-Number(b.id===this.focusId));
    }
  }
};

const paces=[{id:'easy',name:'轻松逛'},{id:'normal',name:'正常玩'},{id:'full',name:'尽量多看'}];
const scenarios=[{id:'normal',name:'默认数据'},{id:'rain',name:'模拟午后降雨'},{id:'crowded',name:'模拟客流高峰'},{id:'closure',name:'模拟临时闭馆'}];
const tabs=[{id:'map',name:'路线地图',icon:'map'},{id:'timeline',name:'行程时间线',icon:'list'},{id:'guide',name:'旅途锦囊',icon:'bag'}];
const interests=['历史文化','自然风光','美食','艺术','城市漫步'];
const maxTripDays=30;
const maxSights=20;
const transportHints={
  auto:'逐段比较公共交通、步行和骑行。仅在选择「打车优先」时考虑打车。',
  walk:'优先步行，较远路段会比较公共交通和骑行。',
  transit:'优先采用可按时抵达的公交、地铁或轮渡，其余路段比较步行和骑行。',
  bike:'优先安排适合骑行的路段，其余路段比较公共交通和步行。',
  taxi:'允许使用打车，时间线会列出采用的路段和全队预计车费。'
};
function localDate(){const d=new Date();d.setDate(d.getDate()+1);return [d.getFullYear(),String(d.getMonth()+1).padStart(2,'0'),String(d.getDate()).padStart(2,'0')].join('-');}
function defaults(city=''){return {city,hotel:'',date:localDate(),days:1,start:'09:00',end:'19:00',people:2,budget:600,pace:'normal',transportPreference:'auto',maxWalk:45,must:[],avoid:[],interests:['历史文化'],scenario:'normal',arrival:'',departure:''};}
function tripKey(r){return JSON.stringify([r.city,r.date,r.days,r.hotel,r.arrival||'',r.departure||'',r.nightHotels||[],r.customHotel?.lat,r.customHotel?.lon]);}

function carryPreferences(city, previous) {
  const next = defaults(city);
  for (const field of ['date','days','start','end','people','budget','pace','transportPreference','maxWalk']) {
    next[field] = previous[field];
  }
  next.interests = [...previous.interests];
  return next;
}
function toggleList(items,value){return items.includes(value)?items.filter(v=>v!==value):[...items,value];}
function money(value){const n=Number(value);return Number.isFinite(n)?n.toLocaleString('zh-CN',{maximumFractionDigits:1}):'—';}
function freeDayNote(day){
  return '可以在住处附近散步或休息。本日已排项目 ¥'+money(day.cost)+'，餐饮和自选活动另计。';
}
function travelSourceUrl(value){
  if(!value)return '';
  try{
    const url=new URL(value);
    return url.protocol==='https:' && !url.username && !url.password ? url.href : '';
  }catch{return '';}
}
function stopsWithTravel(day){
  const stops=day?.stops || [];
  return stops.map((stop,index)=>{
    const leg=stop.transport;
    const minutes=leg?.minutes ?? stop.travelMin;
    if(index===0 || leg?.mode==='stay' || !minutes)return {...stop,incoming:null};
    const incoming={
      from:leg?.fromName || stops[index-1].name, label:leg?.label || '交通方式未记录', minutes,
      fare:leg?.fare ?? stop.fare, basis:leg?.basis || stop.routeBasis || '',
      detail:leg?.detail || '', sourceUrl:travelSourceUrl(leg?.sourceUrl), mode:leg?.mode
    };
    return {...stop,incoming};
  });
}
function dailyTransport(rows){
  const legs=rows.map(row=>row.incoming).filter(Boolean);
  if(!legs.length)return '';
  const modes=[...new Set(legs.map(leg=>leg.label))].join('、');
  const minutes=legs.reduce((sum,leg)=>sum+leg.minutes,0);
  const fare=legs.every(leg=>Number.isFinite(leg.fare))
    ? '全队交通约 ¥'+money(legs.reduce((sum,leg)=>sum+leg.fare,0)) : '部分交通费用待核实';
  return modes+' · 约 '+minutes+' 分钟 · '+fare;
}
function legFare(leg){
  return Number.isFinite(leg.fare)?'全队交通约 ¥'+money(leg.fare):'交通费用待核实';
}
function formatData(item){
  if(typeof item==='string')return item;
  if(!item || typeof item!=='object')return String(item??'');
  return Object.entries(item).map(([k,v])=>typeof v==='string'?v:k+' '+JSON.stringify(v)).join(' · ');
}
function safeText(value){return String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
async function api(url,body,headers={}){
  const res=await fetch(url,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json',...headers},body:JSON.stringify(body)});
  let json;try{json=await res.json();}catch{throw new Error('服务暂时无法返回数据，请检查本地服务后重试。');}
  if(!res.ok) {
    const detail=json?.detail || json?.error || json?.message;
    const error=new Error(typeof detail==='string'?detail:'请求未通过校验，请检查出行设置。');
    error.steps=Array.isArray(json?.steps)?json.steps:[];
    throw error;
  }
  return json;
}

// Progress is optional. Keep one poll in flight and let the POST supply the final record.
function monitorRun(runId,update){
  const controller=new AbortController();
  const {signal}=controller;
  const poll=async()=>{
    try{
      const response=await fetch('/api/runs/'+runId,{cache:'no-store',signal});
      if(!response.ok)return;
      const {steps}=await response.json();
      if(!signal.aborted && Array.isArray(steps) && steps.length)update(steps);
    }catch{
      // A failed progress request must never interrupt a trip update.
    }finally{
      if(!signal.aborted)timer=setTimeout(poll,500);
    }
  };
  let timer=setTimeout(poll,500);
  return ()=>{clearTimeout(timer);controller.abort();};
}

async function fetchCatalog(city) {
  const suffix = city ? '?city=' + encodeURIComponent(city) : '';
  const catalog = await api('/api/catalog' + suffix);
  if (!catalog.cityInfo || !Array.isArray(catalog.places) || !Array.isArray(catalog.hotels)) {
    throw new Error('目的地资料未加载完整，请重试。');
  }
  return catalog;
}

function compareDay(previous,next,dayIndex){
  const a=previous?.days?.[dayIndex],b=next?.days?.[dayIndex];
  if(!a || !b)return [];
  const original=a.stops.filter(s=>s.kind==='visit'), updated=b.stops.filter(s=>s.kind==='visit');
  const removed=original.filter(s=>!updated.some(n=>n.id===s.id)).map(s=>s.name);
  const added=updated.filter(s=>!original.some(n=>n.id===s.id)).map(s=>s.name);
  const changes=[];
  if(removed.length)changes.push('移出：'+removed.join('、'));
  if(added.length)changes.push('新增：'+added.join('、'));
  if(b.freeDay && !a.freeDay)changes.push('本日已调整为当地自由活动。');
  if(!b.freeDay && a.returnTime!==b.returnTime){
    changes.push(b.returnTime ? '预计抵达终点时间更新为 '+b.returnTime+'。' : '返程待安排。');
  }
  if(previous.totalCost!==next.totalCost)changes.push('全程预计费用由 ¥'+money(previous.totalCost)+' 调整为 ¥'+money(next.totalCost)+'。');
  if(!changes.length && original.some((s,i)=>s.id!==updated[i]?.id || s.start!==updated[i]?.start))changes.push('已更新游览顺序或停留时段。');
  return changes;
}

const app=createApp({
  data(){
    return {
      paces,scenarios,tabs,interests,maxTripDays,transportHints,form:defaults(),catalog:{},loadError:'',busy:'',error:'',
      catalogSequence:0,pendingCity:'',pendingLabel:'',retryCity:'',
      cityQuery:'',cityResults:[],searching:false,searchMessage:'',searchSequence:0,
      sightQuery:'',sightResults:[],sightSearching:false,sightMessage:'',sightSequence:0,extraSights:[],
      activeCover:{},coverPending:false,coverSequence:0,
      lunchEnabled:false,lunch:{place:'',time:'12:00',minutes:50},nightHotels:[],selectedNight:1,
      customHotel:{id:'custom',name:'',lat:'',lon:''},locateHint:'',
      plan:null,dayIndex:0,tab:'map',focusId:'',diffs:[],lastRequest:null,planExtraIds:[],journeyContext:{key:'',reports:[],progress:null},
      dialog:'',dialogError:'',chatText:'',messages:[],chatMode:'',
      dayRules:[],diffDay:0,liveSteps:[],planErrorSteps:[],dialogErrorSteps:[],cancelProgress:null,
      progress:{day:1,time:'13:00',at:'',completed:[],scenario:'normal'},toast:'',toastTimer:0
    };
  },
  computed:{
    destinations(){return this.catalog.destinations || [];},
    chatExamples(){
      const suggestions=['今天会下雨吗','预算调到800元，明天会下雨吗'];
      if(this.plan){
        suggestions.push('第'+(this.dayIndex+1)+'天轻松一点','下午下雨了，帮我重排');
      }else suggestions.push('出发那天穿什么','我想轻松一点');
      return suggestions;
    },
    cityInfo(){return this.catalog.cityInfo || {};},
    cityName(){return this.cityInfo.name || '';},
    coverStyle(){return this.activeCover.cover ? {'--destination-cover':'url('+JSON.stringify(this.activeCover.cover)+')'} : {};},
    places(){
      const base=this.catalog.places || [];
      const active=this.requestBody().extraPlaceIds;
      return [...base,...this.extraSights.filter(p=>active.includes(p.id))];
    },
    hotels(){return this.catalog.hotels || [];},
    nightCount(){return Math.max(0,Math.min(maxTripDays,Number(this.form.days) || 0)-1);},
    catalogReady(){return this.places.length>0 && this.hotels.length>0;},
    citySources(){
      const sources=new Map();
      for(const point of [...this.places,...(this.plan?.discoveredPlaces || [])]){
        const url=this.pointSource(point);
        if(url && !sources.has(url))sources.set(url,{url,name:point.name+'等地点的来源'});
      }
      return [...sources.values()];
    },
    transit(){return this.catalog.transit || [];},
    locations(){return [...this.hotels,...this.transit,...this.places,...(this.form.hotel==='custom' && coordinates(this.customHotel)?[this.customHotel]:[])];},
    replanLocations(){
      const sameTrip=!this.lastRequest || tripKey(this.requestBody())===tripKey(this.lastRequest);
      const priorHotel=this.lastRequest?.customHotel;
      const locations=sameTrip?this.locations:[...this.hotels,...this.transit,...this.catalog.places,...(priorHotel?[priorHotel]:[])];
      const previous=new Set([...this.planExtraIds,...(this.plan?.discoveredPlaces || []).map(p=>p.id)]);
      return [...locations,...this.extraSights.filter(p=>previous.has(p.id) && !locations.some(location=>location.id===p.id))];
    },
    activeDay(){return this.plan?.days?.[this.dayIndex];},
    tripCoverage(){
      if(!this.plan?.discoveryCount)return '';
      const days=this.plan.days.filter(d=>d.stops.some(s=>s.kind==='visit')).length;
      const added=this.plan.discoveredPlaces?.length || 0;
      return this.plan.days.length+' 天中有 '+days+' 天安排游览，共 '+this.plan.visitCount+' 个景点，其中 '+added+' 个来自本次补搜。';
    },
    hasFreeDays(){return this.plan?.days?.some(day=>day.freeDay);},
    timelineRows(){return stopsWithTravel(this.activeDay);},
    dayTransport(){return dailyTransport(this.timelineRows);},
    dayVisits(){return this.activeDay?.stops?.filter(s=>s.kind==='visit').length || 0;},
    mapPoints(){
      if(this.plan){
        let n=0;
        return this.timelineRows.map(s=>{
          const source=this.replanLocations.find(p=>p.id===s.id) || {};
          return {...source,...s,isHotel:s.kind==='hotel' || this.hotels.some(h=>h.id===s.id) || s.id==='custom',stopNo:s.kind==='visit'?++n:null};
        }).filter(coordinates);
      }
      return [...this.places.map(p=>({...p,isHotel:false})),...this.hotels.map(p=>({...p,isHotel:true})),...(this.form.hotel==='custom' && coordinates(this.customHotel)?[{...this.customHotel,isHotel:true}]:[])];
    },
    selectedPoint(){return this.mapPoints.find(p=>p.id===this.focusId);},
    dirty(){return !!this.plan && JSON.stringify(this.requestBody())!==JSON.stringify(this.lastRequest);},
    progressVisits(){return (this.plan?.days?.[this.progress.day-1]?.stops || []).filter(s=>s.kind==='visit');},
    sourceItems(){
      let s=this.plan?.sources || this.catalog.sources;
      if(s && !Array.isArray(s))s=[s];
      if(s?.length)return s;
      return [this.catalog.note || '地点和营业、费用信息采用本地演示目录。', '生成行程后可在这里查看执行记录。'];
    },
    sourceSummary(){
      if(!this.plan)return this.catalog.note || '选择城市后查看景点来源。';
      const lines=(this.plan.sources || []).map(formatData);
      const forecast=lines.some(s=>s.includes('天气 · 演示数据'))?'采用演示天气':lines.some(s=>s.includes('天气 · 和风天气 ·'))?'已查询天气预报':'天气待核实';
      const scenario=this.lastRequest?.scenario!=='normal'?'含演示情景，':'';
      return scenario+forecast+'。交通依据可在时间线逐段查看。'+(this.plan.unpricedVisits?'待核实的门票另计。':'客流与费用为参考估算。')+(this.hasFreeDays?'自由活动日的餐饮和自选活动另计。':'');
    },
    dayWarnings(){
      const overall=(this.plan?.warnings || []).filter(w=>!/^第\s*\d+\s*天[：:]/.test(w));
      return [...new Set([...overall,...(this.activeDay?.warnings || [])])];
    },
    dayTips(){return [...new Set([...(this.plan?.tips || []),...(this.activeDay?.tips || [])])];}
  },
  watch:{
    nightCount(count){this.selectedNight=Math.min(this.selectedNight,Math.max(1,count));},
    'form.days'(days){this.dayRules=this.dayRules.filter(rule=>rule.day<=days);}
  },
  mounted(){
    const city=new URLSearchParams(window.location.search).get('city') || '';
    this.loadCatalog(city);
    document.getElementById('setup')?.addEventListener('invalid',e=>{const d=e.target.closest('details');if(d)d.open=true;},true);
  },
  beforeUnmount(){clearTimeout(this.toastTimer);this.cancelProgress?.();},
  methods:{
    money,formatData,legFare,freeDayNote,
    async runAgent(url,payload){
      this.cancelProgress?.();
      this.liveSteps=[];
      const id=Array.from(crypto.getRandomValues(new Uint8Array(16)),byte=>byte.toString(16).padStart(2,'0')).join('');
      const cancel=monitorRun(id,steps=>{
        const added=steps.length>this.liveSteps.length;
        if(this.busy==='plan' && !this.liveSteps.length)this.scrollRoute();
        const chat=this.$refs.historyEl;
        const atBottom=chat && chat.scrollHeight-chat.scrollTop-chat.clientHeight<40;
        this.liveSteps=steps;
        if(added && this.busy==='chat' && atBottom)this.scrollChat();
      });
      this.cancelProgress=cancel;
      try{
        return await api(url,payload,{'X-Run-Id':id});
      }finally{
        cancel();
        if(this.cancelProgress===cancel){this.cancelProgress=null;this.liveSteps=[];}
      }
    },
    ruleLabel(rule){
      const parts=[];
      if(rule.pace)parts.push(paces.find(p=>p.id===rule.pace)?.name);
      if(rule.rainStart!=null && rule.rainEnd!=null){
        const end=rule.rainEnd===23?'24:00':(rule.rainEnd+1)+':00';
        parts.push(rule.rainStart+':00–'+end+' 避雨');
      }
      if(rule.avoid?.length){
        const points=[...(this.catalog.places || []),...this.extraSights];
        parts.push('跳过'+rule.avoid.map(id=>points.find(p=>p.id===id)?.name || '指定景点').join('、'));
      }
      return parts.join(' · ');
    },
    pointSource(p){return /^https:\/\/(?:[a-z-]+\.(?:wikivoyage|wikipedia)\.org|www\.openstreetmap\.org|(?:www\.)?(?:amap|gaode)\.com)\//.test(p.source || '')?p.source:'';},
    sightSource(p){
      const url=travelSourceUrl(p.source);
      if(!url)return p.source || '目的地目录';
      const host=new URL(url).hostname;
      if(/\.(wikivoyage|wikipedia)\.org$/.test(host))return host.includes('wikivoyage')?'维基导游':'维基百科';
      if(host==='www.openstreetmap.org')return 'OpenStreetMap';
      if(/^(www\.)?(amap|gaode)\.com$/.test(host))return '高德地图';
      return host;
    },
    sightLocation(p){
      return p.address || (coordinates(p)?Number(p.lat).toFixed(4)+'°, '+Number(p.lon).toFixed(4)+'°':'');
    },
    clearSightSearch(){
      this.sightSequence++;this.sightResults=[];this.sightMessage='';this.sightSearching=false;
    },
    async searchSights(){
      const query=this.sightQuery.trim(),city=this.catalog.cityId;
      this.clearSightSearch();
      if(!query || !city || this.busy)return;
      const sequence=this.sightSequence;
      this.sightSearching=true;
      try{
        const data=await api('/api/destinations/'+encodeURIComponent(city)+'/sights/search?q='+encodeURIComponent(query));
        if(sequence!==this.sightSequence)return;
        this.sightResults=data.results;
        if(!data.results.length)this.sightMessage='在'+this.cityName+'没有找到“'+query+'”，试试景点全名或其他关键词。';
      }catch(e){
        if(sequence===this.sightSequence)this.sightMessage=e instanceof TypeError?'景点搜索暂时无法连接，请重试。':e.message;
      }finally{
        if(sequence===this.sightSequence)this.sightSearching=false;
      }
    },
    addSight(place){
      if(this.busy || this.form.must.includes(place.id))return;
      const extra=!this.catalog.places.some(p=>p.id===place.id);
      const active=this.requestBody().extraPlaceIds;
      if(extra && !active.includes(place.id) && active.length>=maxSights){
        this.notify('每次行程最多可添加 '+maxSights+' 个目录外景点。请先移除一个。');
        return;
      }
      if(!this.selectMust(place.id))return;
      if(extra && !this.extraSights.some(p=>p.id===place.id))this.extraSights.push(place);
      if(!this.plan)this.focusId=place.id;
    },
    clearSearch(){
      this.searchSequence++;this.cityResults=[];this.searchMessage='';this.searching=false;
    },
    async searchCity(){
      const query=this.cityQuery.trim();
      if(!query)return;
      this.clearSearch();
      const seq=this.searchSequence;this.searching=true;
      try{
        const data=await api('/api/destinations/search?q='+encodeURIComponent(query));
        if(seq!==this.searchSequence)return;
        this.cityResults=data.results;
        this.searchMessage=data.results.length?'选择目的地':'没有找到“'+query+'”。可以试试城市全名、拼音或英文名。';
      }catch(e){if(seq===this.searchSequence)this.searchMessage=e.message;}
      finally{if(seq===this.searchSequence)this.searching=false;}
    },
    chooseCity(city){
      this.cityQuery=city.name;this.clearSearch();this.loadCatalog(city.id,city.name);
    },
    async updateCover(info){
      const seq=++this.coverSequence;
      this.activeCover=info.cover ? info : {};this.coverPending=true;
      try{
        const cover=info.cover ? info : await api('/api/destinations/'+encodeURIComponent(info.id)+'/cover');
        if(seq!==this.coverSequence || !cover.cover)return;
        const photo=new Image();photo.src=cover.cover;await photo.decode();
        if(seq===this.coverSequence)this.activeCover=cover;
      }catch{if(seq===this.coverSequence)this.activeCover={};}
      finally{if(seq===this.coverSequence)this.coverPending=false;}
    },
    async loadCatalog(city='',label=''){
      if(this.busy && this.busy!=='destination')return;
      if(city && city===this.catalog.cityId && this.catalogReady && !this.loadError && !this.busy)return;
      const sequence=++this.catalogSequence;
      this.clearSearch();this.clearSightSearch();this.pendingCity=city;this.pendingLabel=label || this.destinations.find(d=>d.id===city)?.name || '';this.busy='destination';this.loadError='';
      try{
        const catalog=await fetchCatalog(city);
        if(sequence!==this.catalogSequence)return;
        this.useCatalog(catalog);
      }catch(e){
        if(sequence!==this.catalogSequence)return;
        this.retryCity=city;
        this.loadError=(this.pendingLabel ? '切换到'+this.pendingLabel+'失败。' : '')+(e.message || '本地服务未连接。');
      }finally{
        if(sequence===this.catalogSequence){this.busy='';this.pendingCity='';this.pendingLabel='';}
      }
    },
    useCatalog(catalog){
      const changed=catalog.cityId!==this.catalog.cityId;
      this.catalog=catalog;this.loadError='';this.retryCity='';
      if(!changed)return;
      this.clearSightSearch();this.sightQuery='';this.extraSights=[];
      this.clearSearch();this.cityQuery='';this.updateCover(catalog.cityInfo);
      this.customHotel={id:'custom',name:'',lat:'',lon:''};this.locateHint='';
      this.lunch={place:'',time:'12:00',minutes:50};
      this.progress={day:1,time:'13:00',at:'',completed:[],scenario:'normal'};
      this.plan=null;this.lastRequest=null;this.planExtraIds=[];this.dayIndex=0;this.diffs=[];this.focusId='';this.tab='map';
      this.messages=[];this.chatMode='';this.chatText='';this.error='';this.dialogError='';this.toast='';
      this.fillRequest(carryPreferences(catalog.cityId,this.form));
      document.title='山河行笺 · '+catalog.city+'旅行规划助手';
      const url=new URL(window.location.href);
      url.searchParams.set('city',catalog.cityId);
      window.history.replaceState(window.history.state,'',url);
    },
    requestBody(){
      const r={...this.form,must:[...this.form.must],avoid:[...this.form.avoid],interests:[...this.form.interests]};
      const rules=this.dayRules.filter(rule=>rule.day<=r.days);
      if(rules.length)r.dayRules=rules;
      if(!r.arrival)delete r.arrival;
      if(!r.departure)delete r.departure;
      if(this.lunchEnabled)r.lunch={...this.lunch};
      const nights=Array.from({length:this.nightCount},(_,i)=>this.nightHotels[i] || r.hotel);
      if(nights.some(n=>n!==r.hotel))r.nightHotels=nights;
      if(r.hotel==='custom')r.customHotel={...this.customHotel,lat:Number(this.customHotel.lat),lon:Number(this.customHotel.lon),
        coordSystem:this.customHotel.coordSystem || (this.cityInfo.dynamic?'WGS84':'GCJ02')};
      if(this.journeyContext.key===tripKey(r)){
        if(this.journeyContext.reports.length)r.reports=[...this.journeyContext.reports];
        if(this.journeyContext.progress)r.replan={...this.journeyContext.progress};
      }
      const referenced=new Set([...r.must,...r.avoid,...rules.flatMap(rule=>rule.avoid || []),r.lunch?.place,...(r.reports || []).map(report=>report.place),
        r.replan?.at,...(r.replan?.completed || [])]);
      const base=this.catalog.places || [];
      r.extraPlaceIds=this.extraSights.filter(p=>referenced.has(p.id) && !base.some(b=>b.id===p.id)).map(p=>p.id);
      return r;
    },
    withPlanSights(req){
      const extraPlaceIds=[...new Set([...req.extraPlaceIds,...this.planExtraIds])];
      if(extraPlaceIds.length>maxSights)throw new Error('原行程和当前选择合计超过 '+maxSights+' 个目录外景点。请减少新增景点后重试。');
      return {...req,extraPlaceIds};
    },
    fillRequest(req){
      if(!req || typeof req!=='object')return;
      const next={...defaults(this.catalog.cityId),...req};
      const clean={};for(const key of Object.keys(defaults()))clean[key]=next[key];
      clean.must=Array.isArray(clean.must)?clean.must:[];clean.avoid=Array.isArray(clean.avoid)?clean.avoid:[];clean.interests=Array.isArray(clean.interests)?clean.interests:[];
      this.dayRules=Array.isArray(req.dayRules)?req.dayRules.filter(rule=>rule.day<=clean.days):[];
      this.form=clean;this.lunchEnabled=Boolean(req.lunch);if(req.lunch)this.lunch={...req.lunch};
      this.nightHotels=Array.isArray(req.nightHotels)?req.nightHotels.map(hotel=>hotel===req.hotel?'':hotel):[];
      if(req.customHotel)this.customHotel={...req.customHotel};
      this.journeyContext={key:tripKey(this.requestBody()),reports:Array.isArray(req.reports)?[...req.reports]:[],progress:req.replan?{...req.replan}:null};
    },
    clearCoordinates(){this.customHotel.lat='';this.customHotel.lon='';delete this.customHotel.coordSystem;this.locateHint='';},
    async locateHotel(){
      if(this.busy || !this.customHotel.name)return;
      this.busy='locate';this.locateHint='';
      try{const out=await api('/api/lodging',{query:this.customHotel.name,city:this.catalog.cityId});if(!coordinates(out.hotel))throw new Error('未取得坐标。');this.customHotel={...out.hotel,id:'custom'};this.locateHint='已取得坐标，请核对酒店名称。';}
      catch(e){this.locateHint=e.message+' 也可以手动填写经纬度或选择附近地标。';}
      finally{this.busy='';}
    },
    sanity(r){
      if(!r.hotel)return '请先选择住处或附近地标。';
      if(r.hotel==='custom' && (!this.customHotel.name || !coordinates(this.customHotel)))return '请补全住宿名称和坐标。';
      if(r.hotel==='custom' && this.cityInfo.bounds){
        const [west,south,east,north]=this.cityInfo.bounds;
        const {lat,lon}=r.customHotel;
        if(lat<south || lat>north || lon<west || lon>east)return '住宿坐标超出'+this.cityName+'的规划范围。';
      }
      if(!r.start || !r.end || r.start>=r.end)return '最晚抵达时间需要晚于出发时间。';
      if(!r.date || !Number.isInteger(r.days) || r.days<1 || r.days>maxTripDays)return '请选择有效的起始日期和 1 至 '+maxTripDays+' 天的游玩天数。';
      if(r.lunch && (!r.lunch.place || !r.lunch.time || Number(r.lunch.minutes)<=0))return '请补全锁定午餐地点、开始时间和时长。';
      return '';
    },
    toggleInterest(id){this.form.interests=toggleList(this.form.interests,id);},
    selectMust(id){
      if(this.form.must.length>=maxSights){
        this.notify('最多可选 '+maxSights+' 个必去景点。请先移除一个。');
        return false;
      }
      this.form.must.push(id);this.form.avoid=this.form.avoid.filter(v=>v!==id);
      return true;
    },
    toggleMust(id){
      if(!this.form.must.includes(id)){this.selectMust(id);return;}
      this.form.must=this.form.must.filter(value=>value!==id);
    },
    toggleCompleted(id){this.progress.completed=toggleList(this.progress.completed,id);},
    setPace(id){this.form.pace=id;this.form.maxWalk=({easy:30,normal:45,full:60})[id];},
    async generate(){
      if(this.busy || !this.catalogReady)return;
      this.planErrorSteps=[];
      const req=this.requestBody();this.error=this.sanity(req);if(this.error){if(!req.hotel)this.focusHotel();return;}
      this.busy='plan';
      try{
        const payload=req.replan && this.plan?.planId?{...this.withPlanSights(req),priorPlan:{planId:this.plan.planId}}:req;
        const result=await this.runAgent('/api/plan',payload);
        this.fillRequest(req);this.setPlan(result,this.requestBody(),req.replan?req.replan.day-1:0,payload.extraPlaceIds);
        this.notify('行程已生成');this.scrollRoute();
      }
      catch(e){this.error=e.message;this.planErrorSteps=e.steps || [];}
      finally{this.busy='';}
    },
    async demo(){
      if(this.busy || !this.catalogReady)return;
      this.fillRequest({...defaults(this.catalog.cityId),hotel:this.hotels[0].id,transportPreference:this.form.transportPreference});
      await this.generate();
    },
    setPlan(result,req,day=0,usedExtraIds=req.extraPlaceIds){
      if(!result || !Array.isArray(result.days))throw new Error('行程数据格式异常，请重试。');
      for(const point of result.discoveredPlaces || []){
        if(!this.extraSights.some(p=>p.id===point.id))this.extraSights.push(point);
      }
      this.dayIndex=Math.max(0,Math.min(day,result.days.length-1));
      this.diffDay=this.dayIndex+1;
      const sameTrip=this.lastRequest && tripKey(this.lastRequest)===tripKey(req);
      this.diffs=sameTrip?compareDay(this.plan,result,this.dayIndex):[];
      if(sameTrip){
        const before=this.lastRequest.dayRules?.find(rule=>rule.day===this.diffDay);
        const after=req.dayRules?.find(rule=>rule.day===this.diffDay);
        if(JSON.stringify(before)!==JSON.stringify(after)){
          this.diffs.unshift(after?this.ruleLabel(after):'本日恢复全程设置。');
        }
      }
      this.plan=result;this.lastRequest=JSON.parse(JSON.stringify(req));this.planExtraIds=[...usedExtraIds];this.focusId='';this.tab=result.days.some(d=>d.stops?.length)?'timeline':'guide';
      this.error='';
    },
    chooseDay(i){this.dayIndex=i;this.focusId='';},
    dayLabel(day,index){
      const sights=day.stops.filter(s=>s.kind==='visit').map(s=>s.name);
      const preview=day.freeDay?'自由活动':sights.slice(0,2).join('、')+(sights.length>2?'等':'');
      return '第 '+(index+1)+' 天 · '+day.date+(preview?' · '+preview:'');
    },
    stopIcon(k){return ({hotel:'home',visit:'pin',lunch:'food',current:'route',transit:'train'})[k] || 'pin';},
    stopKind(k,i,n){return ({hotel:i===0?'从住处出发':i===n-1?'回到住处':'住宿地标',visit:'游览',lunch:'用餐',current:i===0?'行程起点':i===n-1?'行程终点':'当前位置',transit:'交通枢纽'})[k] || '途经';},
    pointMeta(p){
      if(!this.plan)return p.isHotel?'住宿地标':p.category || '候选景点';
      const time=[p.start,p.end].filter(Boolean).join(' – ');
      return p.incoming ? time+' · '+p.incoming.label+'约 '+p.incoming.minutes+' 分钟' : time;
    },
    focusHotel(){document.getElementById('hotel')?.focus();},
    scrollRoute(){if(window.matchMedia('(max-width:720px)').matches)nextTick(()=>document.getElementById('route-panel')?.scrollIntoView({block:'start'}));},
    async showStop(id){this.tab='timeline';await nextTick();const row=[...document.querySelectorAll('[data-stop]')].find(el=>el.dataset.stop===id);row?.scrollIntoView({block:'nearest'});},
    async openDialog(type){
      this.dialog=type;this.dialogError='';
      await nextTick();if(!this.$refs.dialogEl.open)this.$refs.dialogEl.showModal();
      if(type==='chat')this.scrollChat();
    },
    closeDialog(){if(this.$refs.dialogEl?.open)this.$refs.dialogEl.close();},
    dismissBackdrop(e){if(e.target!==this.$refs.dialogEl)return;const r=e.target.getBoundingClientRect();if(e.clientX<r.left || e.clientX>r.right || e.clientY<r.top || e.clientY>r.bottom)this.closeDialog();},
    async scrollChat(){await nextTick();const el=this.$refs.historyEl;if(el)el.scrollTop=el.scrollHeight;},
    async sendChat(){
      const message=this.chatText.trim();if(!message || this.busy)return;
      const history=this.messages.slice(-8).map(({role,content})=>({role,content}));this.messages.push({role:'user',content:message});this.chatText='';this.dialogError='';this.busy='chat';this.scrollChat();
      try{
        const req=this.requestBody();
        const sameTrip=this.lastRequest && tripKey(req)===tripKey(this.lastRequest);
        const prior=sameTrip && this.plan?.planId?{planId:this.plan.planId}:null;
        const activeDay=prior?this.dayIndex+1:1;
        const out=await this.runAgent('/api/chat',{message,request:prior?this.withPlanSights(req):req,history,priorPlan:prior,activeDay});
        const destination=out.request?.city;
        const usedExtraIds=out.request?.extraPlaceIds || [];
        if(!out.readOnly && destination && destination!==this.catalog.cityId){
          const catalog=await fetchCatalog(destination);
          this.useCatalog(catalog);
          this.messages.push({role:'user',content:message});
        }
        if(!out.readOnly)this.fillRequest(out.request);
        this.messages.push({role:'assistant',content:String(out.reply || '已更新出行设置。'),steps:out.steps});
        this.chatMode=out.engine?'处理方式 · '+out.engine:'';
        if(out.plan){
          const target=out.focusDay?out.focusDay-1:this.dayIndex;
          this.setPlan({...out.plan,steps:out.steps},this.requestBody(),target,usedExtraIds);
          this.notify(out.focusDay?'第 '+out.focusDay+' 天行程已更新':'行程已随对话更新');
        }
      }catch(e){this.dialogError=e.message;this.dialogErrorSteps=e.steps || [];this.chatText=message;this.messages.pop();}
      finally{this.busy='';this.scrollChat();}
    },
    openReplan(){
      if(!this.plan)return;this.progress.day=this.dayIndex+1;this.resetProgress();this.progress.scenario=this.form.scenario;this.openDialog('replan');
    },
    resetProgress(){
      const day=this.plan?.days?.[this.progress.day-1];const s=day?.stops?.[0];
      const current=this.lastRequest?.replan?.day===this.progress.day?this.lastRequest.replan:null;
      this.progress.time=current?.time || s?.end || this.lastRequest?.start || '09:00';this.progress.at=current?.at || s?.id || this.lastRequest?.hotel || '';this.progress.completed=[...(current?.completed || [])];
    },
    async applyReplan(){
      if(this.busy || !this.plan)return;
      const completed=this.progress.completed.filter(id=>this.progressVisits.some(s=>s.id===id && s.end<=this.progress.time));
      const current=this.requestBody(),sameTrip=tripKey(current)===tripKey(this.lastRequest);
      const req={...this.lastRequest,...(sameTrip?{must:current.must,avoid:current.avoid,extraPlaceIds:current.extraPlaceIds,dayRules:current.dayRules}:{}),
        transportPreference:this.form.transportPreference,scenario:this.progress.scenario,replan:{day:this.progress.day,time:this.progress.time,at:this.progress.at,completed}};
      this.dialogError='';this.busy='replan';
      try{
        const payload=this.withPlanSights(req);
        const res=await this.runAgent('/api/plan',{...payload,priorPlan:{planId:this.plan.planId}});
        this.fillRequest(req);this.setPlan(res,this.requestBody(),this.progress.day-1,payload.extraPlaceIds);this.closeDialog();this.notify('剩余行程已重新计算');this.scrollRoute();
      }catch(e){this.dialogError=e.message;this.dialogErrorSteps=e.steps || [];}
      finally{this.busy='';}
    },
    notify(text){clearTimeout(this.toastTimer);this.toast=text;this.toastTimer=setTimeout(()=>this.toast='',2400);},
    downloadCard(){
      if(!this.plan)return;
      const p=this.plan,r=this.lastRequest || {},esc=safeText;
      const title=this.cityName+'旅行行程卡';
      const list=xs=>'<ul>'+(xs || []).map(x=>'<li>'+esc(formatData(x))+'</li>').join('')+'</ul>';
      const sections=p.days.map((d,i)=>{
        const heading='<section><h2>第 '+(i+1)+' 天 · '+esc(d.date)+'</h2>';
        if(d.freeDay)return heading+'<h3>在'+esc(this.cityName)+'自由活动</h3><p>'+esc(freeDayNote(d))+'</p>'+list(d.tips)+list(d.warnings)+'</section>';
        const rows=stopsWithTravel(d);
        const stops=rows.map(s=>{
          const leg=s.incoming;
          let travel='';
          if(leg){
            const facts=['从'+leg.from+'出发',leg.label,'约 '+leg.minutes+' 分钟',legFare(leg)];
            travel='<p>'+facts.map(esc).join(' · ')+(leg.detail?'<br>'+esc(leg.detail):'')+
              (leg.basis?'<br><small>'+esc(leg.basis)+'</small>':'')+
              (leg.sourceUrl?' <a href="'+esc(leg.sourceUrl)+'" rel="noopener noreferrer">线路来源</a>':'')+'</p>';
          }
          return '<li><b>'+esc(s.start)+' – '+esc(s.end)+'　'+esc(s.name)+'</b>'+travel+
            '<br>游览步行 '+esc(s.walkMin || 0)+' 分钟 · 等候 '+esc(s.queueMin || 0)+' 分钟 · 本站合计约 ¥'+
            esc(money(s.cost || 0))+'<br>'+esc(s.tip || '')+'</li>';
        }).join('');
        const arrival=d.returnConfirmed===false || !d.returnTime?'返程待安排':'预计抵达 '+d.returnTime;
        const transport=dailyTransport(rows);
        return heading+'<p>'+esc(arrival)+' · 当日 ¥'+esc(money(d.cost))+
          '</p>'+(transport?'<p>本日交通 · '+esc(transport)+'</p>':'')+'<ol>'+stops+'</ol>'+list(d.tips)+list(d.warnings)+'</section>';
      }).join('');
      const costLabel=this.hasFreeDays?'已排项目预计':'全程预计';
      const markup='<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>'+esc(title)+'</title><style>body{max-width:710px;margin:30px auto;padding:0 18px;color:#264538;background:#faf9f3;font:16px/1.7 system-ui,sans-serif}h1,h2{font-family:serif}section{border-top:1px solid #bbc8b7}li{margin:6px 0}small{color:#50634b}@media print{body{background:white}section{break-inside:avoid}}</style><h1>'+esc(title)+'</h1><p>'+esc(r.people)+' 人 · '+costLabel+' ¥'+esc(money(p.totalCost))+(p.unpricedVisits?'，另有 '+p.unpricedVisits+' 处门票待核实':'')+' · 预算 ¥'+esc(money(r.budget))+'</p>'+sections+'<h2>随身小贴士</h2>'+list(p.tips)+'<h2>避雷与提醒</h2>'+list(p.warnings)+'<h2>数据来源</h2>'+list(this.sourceItems)+'<small>保存时间 '+esc(new Date().toLocaleString('zh-CN'))+'。离线卡片保存的是此刻的路线与数据。</small></html>';
      const url=URL.createObjectURL(new Blob([markup],{type:'text/html;charset=utf-8'}));
      const a=document.createElement('a');a.href=url;a.download=title+'-'+(r.date || '行程')+'.html';document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),5000);this.notify('行程卡已生成，可离线打开');
    }
  }
});
app.component('ui-icon',UiIcon);
app.component('run-steps',RunSteps);
app.component('route-map',RouteMap);
app.mount('#app');
