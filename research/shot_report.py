"""Self-contained report. All dynamic text is numeric or selected from local labels."""
import json

def render(data):
    return PAGE.replace('/*DATA*/',json.dumps(data,ensure_ascii=False,allow_nan=False).replace('<','\\u003c'))


PAGE = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>球路对照</title>
<style>
body{margin:0 auto;padding:24px;max-width:1160px;background:#10181c;color:#e7eff1;font:15px/1.6 "Microsoft YaHei",sans-serif}
h1{font-size:25px;margin:4px 0}header,nav,.controls{display:flex;flex-wrap:wrap;align-items:center;gap:16px}
header{justify-content:space-between}small,p,th{color:#a3b8bd}b{color:#ffbd61}
canvas{display:block;width:100%;border-radius:12px;background:#124539}
section{background:#19262c;border-radius:12px;padding:14px 20px;margin:14px 0}
input{accent-color:#56d9bd}input[type=range]{flex:1;min-width:120px}
select,button{background:#283a42;color:white;padding:7px 14px;border:1px solid #47616a;border-radius:7px}
table{border-collapse:collapse;width:100%;text-align:right;font-variant-numeric:tabular-nums}td,th{padding:7px;border-bottom:1px solid #32434a}
tr:hover{background:#2c4149;cursor:pointer}th:first-child,td:first-child{text-align:left}
</style>
<header><h1>球路对照</h1><small id="stamp"></small></header>
<section id="result"></section>
<nav><select id="ball"></select><label style="color:#79f9ac"><input id="pred" type="checkbox" checked>出杆前预测</label>
<label style="color:#ffbd61"><input id="real" type="checkbox" checked>实测</label>
<label id="redoLabel" style="color:#8ecfff"><input id="redo" type="checkbox">实测初速重算</label></nav>
<p><canvas id="field" width="1600" height="860"></canvas></p>
<div class="controls"><button id="play">播放</button><input type="range" id="seek" min="0"><output id="clock"></output><button id="full">全程</button></div>
<section style="overflow:auto"><strong>按球查看误差</strong>　<small>点击行定位到首次偏离 5 px 的采样帧。单位为像素和毫秒。</small>
<table><thead><tr><th>球号</th><th>首次 ≥5 px</th><th>均方根</th><th>最大偏差</th><th>峰值时刻</th><th>末次偏差</th><th>重算均方根</th></tr></thead><tbody id="rows"></tbody></table></section>
<p id="note"></p><p>画面按实际采样连线，采样间隔内的碰撞可能无法直接观察。误差按同一时刻的球心距离计算，预测进袋后不再比较该球。重算只用于诊断，不替换出杆前预测。</p>
<script>
const d=/*DATA*/,s=d.summary,$=id=>document.getElementById(id),ctx=$('field').getContext('2d'),actual={},seek=$('seek');
const fmt=x=>x==null?'—':Number(x).toFixed(2),name=i=>Number(i)===0?'白球':'#'+i;
$('stamp').textContent=d.id+(d.complete?'':' · 采样中断');
for(const f of d.frames)for(const [i,x,y] of f.balls)(actual[i]??=[]).push([s.clock==='physics'?f.tick:f.ms,x,y]);
const e=s.first_error,evt=e?.preceding_event,fc=d.prediction?.first_contact;
let text=!d.prediction?'未获得出杆前球位，只显示实际采样。':e?name(e.ball)+' 在 '+e.ms+' ms 首次偏离至少 5 px。此前最近的预测事件为 '+(evt?({rail:'撞库',ball:'碰球',pocket:'进袋'}[evt.type])+' '+evt.time_ms+' ms':'无')+'。':'共同采样区间内未记录到 ≥5 px 的位置偏差。';
if(d.prediction)text+=' 预测首碰 '+(fc?name(fc.ball)+' · '+fc.time_ms+' ms':'无')+'，最早观测到移动的目标球 '+(s.first_movers.map(name).join('、')||'无')+'。';
if(d.prediction?.engine)text+=' 原生 DLL 计算，每 1 ms 采样，首碰按首个移动的目标球估计，不单列撞库事件。';
else if(d.native_error)text+=' 原生引擎不可用，本杆为快速模型。';
if(s.next_tick_matches)text+=' 有 '+s.next_tick_matches+' 个球心样本与实测初速重算的下一毫秒精确相同。误差仍按原时刻统计。';
if(d.planned_force!=null){
 text+=' F8 目标力度 '+fmt(100*d.planned_force)+'%。';
 if(d.game_force!=null)text+=' 游戏力度 '+fmt(100*d.game_force)+'%，相差 '+fmt(100*(d.game_force-d.planned_force))+' 个百分点。';
}
if(s.initial_shifts?.length)text+=' 开球时位置与预览不同的球 '+s.initial_shifts.map(name).join('、')+'。';
if(s.pocket_mismatch?.length)text+=' 预测进袋与实际消失不一致的球 '+s.pocket_mismatch.map(name).join('、')+'。';
$('result').textContent=text;
if(d.shot){
 const info=document.createElement('div');
 info.textContent='预测方向 '+fmt(Math.atan2(d.shot.direction[1],d.shot.direction[0])*180/Math.PI)+'° · 预测力度 '+fmt(d.shot.force*100)+'% · 初速 '+fmt(d.shot.force*5.6)+' · '+(d.calibration_sample?'纳入校准样本':'未纳入校准');
 $('result').append(info)
}
const diag=document.createElement('div');diag.style.color='#9ac8ff';diag.textContent=d.measured_replay?'实际减预测：初速差 '+fmt(s.speed_error)+'，方向差 '+fmt(s.angle_error)+'°。实测初始旋转 '+d.launch.slice(2).map(fmt).join(' / ')+'。':'实测初始状态未通过验证，跳过重算及校准。';
$('result').append(diag);
if(s.replay_errors){
 const peak=errors=>Math.max(0,...Object.values(errors).map(e=>e.peak_px));
 const msg=document.createElement('div');
 msg.textContent='同刻最大偏差：预测 '+fmt(peak(s.errors))+' px · 重算 '+fmt(peak(s.replay_errors))+' px。'+
 (peak(s.errors)<5?'已比较的球位接近。':peak(s.replay_errors)<.3*peak(s.errors)?'代入实测初始状态后偏差明显缩小，优先检查方向、力度与旋转。':'初始状态不足以解释偏差，请查看首次偏离位置和碰撞事件。');
 $('result').append(msg);
}
$('redoLabel').hidden=!d.measured_replay;
$('note').textContent=s.frames+' 帧 · 最长采样间隔 '+s.max_gap_ms+' ms · '+(s.clock==='physics'?'按物理时钟对齐':'缺少连续物理时钟，按首次采样时间估算，误差可能包含起始延迟');
let ids=[...new Set([...Object.keys(actual),...Object.keys(d.prediction?.paths||{})])].sort((a,b)=>a-b);
$('ball').add(new Option('全部球','all'));
for(const i of ids){
 $('ball').add(new Option(name(i),i));
 const m=s.errors?.[i];if(!m)continue;
 let tr=document.createElement('tr');
 for(const value of [name(i),m.first_5px_ms??'—',fmt(m.rms_px),fmt(m.peak_px),m.peak_ms,fmt(m.last_px),fmt(s.replay_errors?.[i]?.rms_px)]){
 let cell=document.createElement('td');cell.textContent=value;tr.append(cell)}
 tr.onclick=()=>{$('ball').value=i;seek.value=m.first_5px_ms??m.peak_ms;draw()};$('rows').append(tr)
}
seek.max=Math.max(s.duration_ms,d.prediction?.duration||0,d.measured_replay?.duration||0);seek.value=seek.max;
function draw(){
 const t=+seek.value;$('clock').textContent=t+' / '+seek.max+' ms';
 ctx.clearRect(0,0,1600,860);ctx.strokeStyle='#66947d';ctx.lineWidth=4;ctx.strokeRect(46,37,1508,786);
 for(let i of [46,800,1554])for(let j of [37,823]){ctx.beginPath();ctx.arc(i,j,23,0,7);ctx.fillStyle='#081713';ctx.fill()}
 for(const [check,tracks,color,dash] of [['pred',d.prediction?.paths,'#79f9ac',[]],['redo',d.measured_replay?.paths,'#8ecfff',[6,5]],['real',actual,'#ffbd61',[12,5]]]){
 if(!tracks||!$(check).checked)continue;
 for(let i of ids){
 if($('ball').value!=='all'&&$('ball').value!==i)continue;
 let path=tracks[i];if(!path||!path.length||path[0][0]>t)continue;
 ctx.beginPath();ctx.strokeStyle=color;ctx.lineWidth=check==='real'?3:4;ctx.setLineDash(dash);let x,y;
 for(const [ms,a,b] of path){if(ms>t)break;x=800+450*a;y=430-450*b;ctx.lineTo(x,y)}
 ctx.stroke();ctx.setLineDash([]);ctx.beginPath();ctx.arc(x,y,check==='real'?5:9,0,7);ctx.stroke();
 if(check==='real'){ctx.fillStyle='white';ctx.font='18px sans-serif';ctx.fillText(i,x+10,y-9)}
 }}}
for(const id of ['seek','ball','pred','real','redo'])$(id).oninput=draw;
let timer;function stop(){clearInterval(timer);timer=null;$('play').textContent='播放'}
$('play').onclick=()=>{if(timer){stop();return}if(+seek.value>=+seek.max)seek.value=0;$('play').textContent='暂停';let start=performance.now()-Number(seek.value);timer=setInterval(()=>{seek.value=performance.now()-start;draw();if(+seek.value>=+seek.max)stop()},16)};
$('full').onclick=()=>{stop();seek.value=seek.max;draw()};draw();
</script></html>"""
