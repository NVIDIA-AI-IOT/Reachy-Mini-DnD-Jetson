// SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

'use strict';

// A small, dependency-free icosahedron renderer. Rotation is presentation only;
// settle() receives the authoritative d20 value from the encounter API.
class DiceRoller {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    const phi = (1 + Math.sqrt(5)) / 2;
    this.vertices = [[-1,phi,0],[1,phi,0],[-1,-phi,0],[1,-phi,0],[0,-1,phi],[0,1,phi],[0,-1,-phi],[0,1,-phi],[phi,0,-1],[phi,0,1],[-phi,0,-1],[-phi,0,1]].map(v => this.unit(v));
    this.faces = [[0,11,5],[0,5,1],[0,1,7],[0,7,10],[0,10,11],[1,5,9],[5,11,4],[11,10,2],[10,7,6],[7,1,8],[3,9,4],[3,4,2],[3,2,6],[3,6,8],[3,8,9],[4,9,5],[2,4,11],[6,2,10],[8,6,7],[9,8,1]];
    this.motion = window.matchMedia('(prefers-reduced-motion: reduce)');
    this.frame = null;
    this.running = false;
    this.reset();
  }
  unit(v) { const n = Math.hypot(...v); return v.map(x => x / n); }
  cross(a,b) { return [a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]]; }
  multiply(a,b) {
    return [a[3]*b[0]+a[0]*b[3]+a[1]*b[2]-a[2]*b[1],a[3]*b[1]-a[0]*b[2]+a[1]*b[3]+a[2]*b[0],a[3]*b[2]+a[0]*b[1]-a[1]*b[0]+a[2]*b[3],a[3]*b[3]-a[0]*b[0]-a[1]*b[1]-a[2]*b[2]];
  }
  axis(v, angle) { const s=Math.sin(angle/2); return [...v.map(x=>x*s), Math.cos(angle/2)]; }
  rotate(v,q) {
    const u=q.slice(0,3), uv=this.cross(u,v), uuv=this.cross(u,uv);
    return v.map((x,i)=>x+2*(q[3]*uv[i]+uuv[i]));
  }
  interpolate(a,b,t) {
    let dot=a.reduce((sum,x,i)=>sum+x*b[i],0);
    if(dot<0) { b=b.map(x=>-x); dot=-dot; }
    if(dot>.9995) return this.unit(a.map((x,i)=>x+(b[i]-x)*t));
    const theta=Math.acos(Math.min(1,dot)), sin=Math.sin(theta);
    return a.map((x,i)=>(x*Math.sin((1-t)*theta)+b[i]*Math.sin(t*theta))/sin);
  }
  orientation(value) {
    const face=this.faces[(value || 1)-1];
    const normal=this.unit([0,1,2].map(i=>face.reduce((sum,k)=>sum+this.vertices[k][i],0)));
    let q=this.unit([normal[1],-normal[0],0,1+normal[2]]);
    const vertex=this.rotate(this.vertices[face[0]],q);
    q=this.multiply(this.axis([0,0,1],Math.PI/2-Math.atan2(vertex[1],vertex[0])),q);
    return q;
  }
  spinning(seconds) {
    return this.multiply(this.axis([1,0,0],seconds*9+.8),this.multiply(this.axis([0,1,0],seconds*12+.5),this.axis([0,0,1],seconds*6)));
  }
  reset(value=null) {
    cancelAnimationFrame(this.frame);
    if(this.resolve) this.resolve(false);
    this.resolve=null;
    this.promise=null;
    this.running=false;
    this.value=value;
    this.target=null;
    this.paint(this.orientation(value),0,false);
  }
  start() {
    this.reset();
    this.running=true;
    this.started=performance.now();
    this.promise=new Promise(resolve=>{this.resolve=resolve;});
    this.frame=requestAnimationFrame(now=>this.tick(now));
  }
  settle(value) {
    if(!Number.isInteger(value)||value<1||value>20) return Promise.resolve(false);
    if(!this.running) { this.reset(value); return Promise.resolve(true); }
    if(this.target===null) {
      this.target=value;
      this.landStart=Math.max(performance.now(),this.started+(this.motion.matches?0:700));
      this.from=this.spinning((this.landStart-this.started)/1000);
      this.to=this.orientation(value);
    }
    return this.promise;
  }
  tick(now) {
    if(!this.running) return;
    const seconds=(now-this.started)/1000;
    if(this.target!==null && now>=this.landStart) {
      const duration=this.motion.matches?100:600;
      const progress=Math.min(1,(now-this.landStart)/duration);
      const eased=1-Math.pow(1-progress,3);
      this.value=this.target;
      this.paint(this.motion.matches?this.to:this.interpolate(this.from,this.to,eased),this.motion.matches?0:Math.sin(progress*Math.PI)*12*(1-progress),progress<1);
      if(progress===1) {
        this.running=false;
        const done=this.resolve;
        this.resolve=null;
        done(true);
        return;
      }
    } else if(this.motion.matches) {
      this.paint(this.orientation(null),0,false);
    } else {
      this.paint(this.spinning(seconds),Math.abs(Math.sin(seconds*8))*23,true);
    }
    this.frame=requestAnimationFrame(t=>this.tick(t));
  }
  paint(q,bounce,rolling) {
    const ctx=this.ctx,w=this.canvas.width,h=this.canvas.height;
    ctx.clearRect(0,0,w,h);
    const centerX=w/2,centerY=h*.46-bounce,scale=Math.min(w*.34,h*.39);
    const shadow=ctx.createRadialGradient(centerX,h*.88,4,centerX,h*.88,scale*.82);
    shadow.addColorStop(0,`rgba(0,0,0,${.4-bounce*.006})`);
    shadow.addColorStop(1,'rgba(0,0,0,0)');
    ctx.save();ctx.translate(0,h*.44);ctx.scale(1,.5);ctx.fillStyle=shadow;ctx.fillRect(0,0,w,h*2);ctx.restore();
    const transformed=this.vertices.map(v=>this.rotate(v,q));
    const project=v=>[centerX+v[0]*scale*3.8/(3.8-v[2]),centerY-v[1]*scale*3.8/(3.8-v[2])];
    const faces=this.faces.map((indices,index)=>{
      const vertices=indices.map(i=>transformed[i]);
      const center=[0,1,2].map(i=>vertices.reduce((sum,v)=>sum+v[i],0)/3);
      const normal=this.unit(center);
      return {vertices,center,normal,index};
    }).filter(f=>f.normal[2]*3.8-f.normal.reduce((s,n,i)=>s+n*f.center[i],0)>0).sort((a,b)=>a.center[2]-b.center[2]);
    for(const face of faces) {
      const points=face.vertices.map(project);
      const light=Math.max(0,face.normal[0]*-.3+face.normal[1]*.5+face.normal[2]*.81);
      const active=!rolling && face.index===(this.value||1)-1;
      const shade=.33+.67*light;
      ctx.beginPath();ctx.moveTo(...points[0]);ctx.lineTo(...points[1]);ctx.lineTo(...points[2]);ctx.closePath();
      const gradient=ctx.createLinearGradient(points[0][0],points[0][1],points[2][0],points[2][1]);
      gradient.addColorStop(0,`rgb(${Math.round(207*shade)},${Math.round(168*shade)},${Math.round(94*shade)})`);
      gradient.addColorStop(1,`rgb(${Math.round(142*shade)},${Math.round(108*shade)},${Math.round(57*shade)})`);
      ctx.fillStyle=gradient;ctx.fill();ctx.strokeStyle=active?'#f0d69f':'rgba(241,211,148,.46)';ctx.lineWidth=active?1.8:1;ctx.stroke();
      const center=project(face.center);
      const area=Math.abs((points[1][0]-points[0][0])*(points[2][1]-points[0][1])-(points[2][0]-points[0][0])*(points[1][1]-points[0][1]))/2;
      const size=Math.min(52,Math.sqrt(area)*.42);
      if(size>13) {
        ctx.save();ctx.beginPath();ctx.moveTo(...points[0]);ctx.lineTo(...points[1]);ctx.lineTo(...points[2]);ctx.closePath();ctx.clip();
        ctx.textAlign='center';ctx.textBaseline='middle';ctx.font=`600 ${size}px Georgia, serif`;
        ctx.fillStyle=active?'#fff5d7':`rgba(255,239,197,${.35+.48*light})`;
        ctx.shadowColor='rgba(37,24,8,.6)';ctx.shadowBlur=2;ctx.shadowOffsetY=1;
        ctx.fillText(active && this.value===null?'?':String(face.index+1),center[0],center[1]+size*.04);
        ctx.restore();
      }
    }
  }
}

const byId = id => document.getElementById(id);
const ui = Object.fromEntries([
  'engine-status','engine-label','runtime-agent','runtime-model','chat-feed','waiting','error-panel','error-text','retry-button',
  'action-area','active-player','choices','action-form','action-text','send-button',
  'pending-check','check-label','check-detail','roll-check-button',
  'ending','play-again','elapsed','party-roster','hp-value','hp-meter','hp-fill','stage-label',
  'die-number','roll-result','roll-consequence','roll-detail','roll-breakdown','dice-tray','dice-canvas','dice-roll-button','dice-hint','player-count','name-fields',
  'new-adventure','reset-top','action-heading','acting-label','hero-status','hero-class','party-health','party-rule',
  'spell-status','hero-choices','hero-selection-note','adventure-map','ending-title','ending-note','standings','hero-roster','round-progress'
].map(id=>[id,byId(id)]));
const die = new DiceRoller(ui['dice-canvas']);
const adventureMap = new AdventureMap(ui['adventure-map']);
let state=null,generation=0,requestPending=false,pendingKind='',disconnected=false,renderedMessages='';
let receivedAt=performance.now(),pollTimer=null,pendingRollTimer=null,stateReadSequence=0,initializedPlayers=false;
const savedNames=['','','','',''];
let currentSession=null;
// Keep retired sessions beyond the 45-second request timeout so delayed replies
// cannot revive an old adventure. Expiry bounds memory in an unattended demo.
const retiredSessions=new Map();
function retiredSession(next) {
  const now=performance.now();
  for(const [session,until] of retiredSessions) if(until<=now) retiredSessions.delete(session);
  return retiredSessions.has(next.session_id);
}
const chatFeed=ui['chat-feed'];
let chatFollowsLatest=true,chatResizeFrame=0;
let chatWidth=chatFeed.clientWidth,chatHeight=chatFeed.clientHeight;
function scrollChatToLatest() {
  chatFollowsLatest=true;
  chatFeed.scrollTop=chatFeed.scrollHeight;
}
chatFeed.addEventListener('scroll',()=>{
  // Layout changes also emit scroll events; only record a reader's stable viewport.
  if(chatResizeFrame||chatFeed.clientWidth!==chatWidth||chatFeed.clientHeight!==chatHeight) return;
  chatFollowsLatest=chatFeed.scrollHeight-chatFeed.clientHeight-chatFeed.scrollTop<=48;
},{passive:true});
const chatResizeObserver=new ResizeObserver(()=>{
  cancelAnimationFrame(chatResizeFrame);
  const following=chatFollowsLatest;
  chatResizeFrame=requestAnimationFrame(()=>{
    if(following) scrollChatToLatest();
    chatWidth=chatFeed.clientWidth;chatHeight=chatFeed.clientHeight;
    chatResizeFrame=0;
  });
});
chatResizeObserver.observe(chatFeed);

function element(tag,className,text) {
  const node=document.createElement(tag);
  if(className) node.className=className;
  if(text!==undefined) node.textContent=text;
  return node;
}
function showError(message) { ui['error-text'].textContent=message;ui['error-panel'].hidden=false; }
function clearError() { ui['error-panel'].hidden=true; }
async function api(path,data) {
  const controller=new AbortController();
  const deadline=setTimeout(()=>controller.abort(),['/api/message','/api/suggestion','/api/roll'].includes(path)?45000:['/api/audio','/api/audio/outputs'].includes(path)?15000:5000);
  try {
    const options=data===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)};
    const response=await fetch(path,{...options,signal:controller.signal,cache:'no-store'});
    let body;
    try { body=await response.json(); } catch (_) { throw new Error('Could not read the table. Reconnect to continue.'); }
    if(!response.ok) { const error=new Error(body.error||'The table could not finish that request.');error.status=response.status;error.state=body.state;throw error; }
    return body;
  } finally { clearTimeout(deadline); }
}
function updateNames(preserveInputs=true) {
  if(preserveInputs) ui['name-fields'].querySelectorAll('input').forEach(input=>{savedNames[Number(input.dataset.index)]=input.value;});
  const fields=document.createDocumentFragment();
  for(let i=0;i<Number(ui['player-count'].value);i++) {
    const label=element('label','',`Player ${i+1}`),input=element('input');
    input.type='text';input.id=`player-name-${i+1}`;input.maxLength=24;input.autocomplete='off';
    input.placeholder=`Player ${i+1}`;input.value=savedNames[i];input.dataset.index=String(i);label.htmlFor=input.id;
    label.append(input);fields.append(label);
  }
  ui['name-fields'].replaceChildren(fields);
}
function renderMessages() {
  const messages=state.messages||[],signature=JSON.stringify(messages);
  if(signature===renderedMessages) return;
  renderedMessages=signature;
  const fragment=document.createDocumentFragment();
  messages.forEach(message=>{
    const role=['dm','player','system'].includes(message.role)?message.role:'system';
    if(role==='system'&&message.name==='Dice') {
      const details=element('details','roll-event');
      const match=(message.text||'').match(/^(.+?): d20 (\d+) \+ (\d+) = (\d+) vs DC (\d+) — (success|setback)/u);
      const summary=element('summary','',match?`${match[1]} rolled ${match[2]}`:'Dice result');
      if(match) summary.append(element('span',`roll-outcome ${match[6]}`,match[6]==='success'?'Success':'Setback · −1 HP'));
      details.append(summary,element('p','roll-calculation',message.text||''));
      if(message.tool?.name==='roll_dice'&&message.tool.source==='hermes') {
        details.dataset.tool='roll_dice';
        details.append(element('p','roll-calculation','Hermes · roll_dice'));
      }
      fragment.append(details);
      return;
    }
    const article=element('article',`message ${role}`),heading=element('div','message-heading');
    heading.append(element('span','',message.name||({dm:'Dungeon Master',player:'Player',system:'Dice'})[role]));
    // Keep provenance available without repeating technical badges in the chat.
    if(message.source) article.title=message.source==='hermes'?'Hermes Dungeon Master':'Prepared encounter text';
    article.append(heading,element('div','message-text',message.text||''));
    if(role==='dm'&&message.security) article.append(securityDisclosure(message.security));
    fragment.append(article);
  });
  ui['chat-feed'].replaceChildren(fragment);
  const fallbackCount=state.narration_fallback_count??(state.events||[]).filter(event=>event.type==='narration_fallback').length;
  if(fallbackCount) {
    ui['chat-feed'].append(element('p','fallback-note',`Prepared narration was used for ${fallbackCount} ${fallbackCount===1?'reply':'replies'}.`));
  }
  requestAnimationFrame(scrollChatToLatest);
}
function activePlayer() {
  return (state?.players||[]).find(player=>String(player.id)===ui['active-player'].value)||null;
}
function playerCanAct(player) {
  return Boolean(player&&(state.status==='setup'||((player.status||'active')==='active'&&Number(player.hp??state.hp)>0)));
}
function turnPlayerId() {
  // The last check ends the game before its narration finishes. Keep its
  // actor visible until the committed results identify the winner.
  if(state?.status!=='active'&&!state?.busy) return null;
  return state.pending_check?.player_id??state.current_player_id??null;
}
function playerOwnsTurn(player) {
  const owner=turnPlayerId();
  return Boolean(player&&(owner===null||String(player.id)===String(owner)));
}
function playerChoices() {
  const player=activePlayer();
  if(!player||state.status==='setup') return [];
  return state.choices_by_player?.[String(player.id)]||state.choices||[];
}
function renderPlayers() {
  const chosen=ui['active-player'].value,players=state.players||[];
  const firstAvailable=players.find(player=>state.status==='setup'?!player.hero:playerCanAct(player))||players[0];
  const owner=turnPlayerId();
  const selected=players.find(player=>owner!==null&&String(player.id)===String(owner))||
    (state.results_final&&players.find(player=>(state.winner_ids||[]).map(String).includes(String(player.id))))||
    players.find(player=>String(player.id)===chosen&&playerCanAct(player))||firstAvailable;
  ui['active-player'].replaceChildren(...players.map(player=>{
    const label=player.hero_name?`${player.name} (${player.hero_name})`:player.name;
    const option=element('option','',label);option.value=player.id;option.disabled=!playerCanAct(player);return option;
  }));
  if(selected) ui['active-player'].value=String(selected.id);
  ui['party-roster'].replaceChildren(...players.map(player=>element('span','',player.hero_name?`${player.name}: ${player.hero_name}`:player.name)));
  ui['hero-roster'].hidden=players.length<2;
  ui['hero-roster'].replaceChildren(...players.map((player,index)=>{
    const card=element('div','hero-roster-item');card.dataset.playerId=String(player.id);
    card.dataset.playerNumber=String(index+1);card.dataset.status=player.status||'active';
    const ownsTurn=owner!==null&&String(player.id)===String(owner);
    const choosing=state.status==='setup'&&String(player.id)===String(selected?.id);
    card.dataset.active=String(ownsTurn);
    card.setAttribute('role','listitem');
    if(ownsTurn) card.setAttribute('aria-current','true');
    const place=state.journey?.locations?.[Math.min(Number(player.journey_stage)||0,4)]?.name||'Gate';
    const outcome=({victory:'Treasure',retreat:'Retreated',escape:'Escaped'})[player.status];
    const maxHp=Math.max(1,Number(player.max_hp)||3),hp=Math.max(0,Math.min(maxHp,Number(player.hp)||0));
    const health=element('span','hero-roster-detail',`HP ${hp} / ${maxHp}`);
    health.setAttribute('aria-label',`${player.name}: ${hp} of ${maxHp} hit points`);
    card.dataset.lowHealth=String(hp<=1);
    card.append(element('span','hero-roster-badge',`P${index+1}`),element('span','hero-roster-name',player.name),
      health,element('span','hero-roster-state',ownsTurn?'Your turn':choosing?'Choosing':outcome||''));
    card.title=`${player.name}, ${player.hero_name||'Choose a hero'}, ${hp} of ${maxHp} HP, ${outcome||place}, ${player.attempts||0} rolls`;
    return card;
  }));
  if(!initializedPlayers&&players.length) {
    players.forEach((player,index)=>{savedNames[index]=player.name;});ui['player-count'].value=String(players.length);updateNames(false);initializedPlayers=true;
  }
}
function renderHeroes() {
  const setup=state.status==='setup',player=activePlayer();
  ui['hero-choices'].hidden=!setup;
  ui['party-rule'].hidden=!setup;
  ui['hero-choices'].replaceChildren();
  ui['hero-selection-note'].hidden=!setup||!player?.hero;
  ui['hero-selection-note'].textContent=player?.hero?`${player.hero_name} chosen. Select another player to choose their hero.`:'';
  if(!setup) return;
  ui['hero-choices'].replaceChildren(...(state.hero_classes||[]).map(hero=>{
    const button=element('button','hero-choice');button.type='button';button.dataset.heroId=hero.id;
    button.setAttribute('aria-pressed',String(player?.hero===hero.id));
    button.append(element('span','hero-name',hero.name),element('span','hero-description',hero.description),element('span','hero-ability',hero.ability));
    button.addEventListener('click',()=>chooseHero(hero.id));return button;
  }));
}
function renderChoices() {
  const choices=playerChoices();
  ui['choices'].style.setProperty('--choice-count',String(Math.max(1,Math.min(3,choices.length))));
  ui['choices'].replaceChildren(...choices.map(choice=>{
    const button=element('button','choice-button');button.type='button';button.dataset.actionId=choice.id;
    button.dataset.unavailable=String(choice.available===false);
    if(choice.description) { button.title=choice.description;button.setAttribute('aria-label',`${choice.label}. ${choice.description}`); }
    const copy=element('span','choice-copy');
    copy.append(element('span','choice-title',choice.label));
    if(choice.description) copy.append(element('span','choice-description',choice.description));
    button.append(copy);
    button.addEventListener('click',()=>submitSuggestion(choice.id));return button;
  }));
  renderHeroes();
}
function renderPendingCheck() {
  const check=state?.pending_check,visible=Boolean(check&&state.status==='active');
  ui['pending-check'].hidden=!visible;
  if(!visible) return;
  const owner=(state.players||[]).find(player=>String(player.id)===String(check.player_id));
  const skill=String(check.skill||'Check').replace(/_/g,' ').replace(/^./,letter=>letter.toUpperCase());
  const bonus=Number(check.bonus)||0;
  ui['check-label'].textContent=`${owner?.name||'Your hero'}: ${check.label||'Try your plan'}`;
  ui['check-label'].title=check.reason||'';
  const owned=String(check.player_id)===String(activePlayer()?.id);
  ui['check-detail'].textContent=`${skill} ${bonus>=0?'+':''}${bonus} · DC ${check.dc}${owned?'':` · ${owner?.name||'Another player'}’s check`}`;
  ui['roll-check-button'].textContent=`${owner?.name||'Your hero'} · Roll D20`;
}
function rollIdentity(roll) {
  return roll?String(roll.id||roll.check_id||JSON.stringify(roll)):'';
}
function visibleRoll() { return state?.pending_check?null:state?.last_roll; }
function renderDice(roll,rolling=false) {
  ui['dice-tray'].classList.toggle('rolling',rolling);
  ui['dice-tray'].classList.toggle('landed',Boolean(roll)&&!rolling);
  ui['dice-tray'].classList.toggle('success',Boolean(roll&&roll.success)&&!rolling);
  ui['dice-tray'].classList.toggle('failure',Boolean(roll&&!roll.success)&&!rolling);
  ui['dice-tray'].setAttribute('aria-busy',String(rolling));
  ui['die-number'].textContent=rolling?'Rolling':roll?`D20 result: ${roll.d20}`:'Not rolled';
  const rollOwner=(state?.players||[]).find(player=>String(player.id)===String(roll?.player_id));
  const checkOwner=(state?.players||[]).find(player=>String(player.id)===String(state?.pending_check?.player_id));
  const outcome=roll?(roll.success?'Success':'Setback'):'';
  ui['roll-result'].textContent=rolling?'Rolling…':roll?`${rollOwner?`${rollOwner.name}: `:''}${outcome}`:checkOwner?`${checkOwner.name}, roll the D20`:'Your adventure awaits';
  const result=(state?.journey?.resolved||[]).at(-1);
  const hpLost=roll?.hp_lost??result?.hp_lost??1;
  const hurt=Boolean(roll&&!roll.success&&!rolling&&hpLost);
  ui['roll-consequence'].hidden=!hurt;
  const location=state?.journey?.locations?.[result?.stage]?.name;
  const consequence=rollOwner?.status==='retreat'?'Retreated':location?`Still at ${location}`:'Try another approach';
  ui['roll-consequence'].textContent=hurt?`${consequence} · ${rollOwner?.name||'Hero'} −${hpLost} HP`:'';
  ui['dice-hint'].hidden=rolling||!state?.pending_check;
  ui['dice-hint'].textContent='Click the die or type “roll dice”';
  ui['roll-result'].className=`roll-result${roll&&!rolling?(roll.success?' success':' failure'):''}`;
  ui['roll-detail'].textContent=rolling?'':roll?`${roll.d20} + ${roll.bonus} = ${roll.total} · DC ${roll.dc}`:'';
  ui['roll-breakdown'].hidden=rolling||!roll;
  if(rolling||!roll) ui['roll-breakdown'].open=false;
}
function renderStatus() {
  const complete=state.status==='complete',setup=state.status==='setup',player=activePlayer();
  const heroChosen=Boolean(player?.hero);
  adventureMap.render(state,player);
  const winners=(state.winner_ids||[]).map(id=>(state.players||[]).find(member=>String(member.id)===String(id))).filter(Boolean);
  const solo=state.players.length===1;
  ui['dice-tray'].classList.toggle('multiplayer',!solo);
  ui['ending-title'].textContent=winners.length?(solo?'Victory — treasure recovered!':`${winners.map(member=>member.name).join(' & ')} ${winners.length===1?'wins!':'share the win!'}`):solo&&player?.status==='retreat'?'Retreat — your hero is out of HP.':'Adventure complete — no treasure recovered.';
  ui['ending-note'].textContent=solo?'':winners.length?'Fewest rolls wins. Ties use remaining HP, then the final roll total.':'Each hero’s journey has ended.';
  ui['standings'].hidden=!complete||solo;
  ui['standings'].replaceChildren(...(state.standings||[]).map(row=>{
    const item=element('li','standing');item.dataset.playerId=String(row.player_id);
    item.dataset.winner=String((state.winner_ids||[]).map(String).includes(String(row.player_id)));
    item.append(element('span','standing-place',String(row.rank??'—')),element('span','standing-name',row.name),
      element('span','standing-detail',`${({victory:'Treasure',retreat:'Retreated',escape:'Escaped'})[row.status]||'On the path'} · ${row.attempts||0} rolls · ${row.hp} HP${row.status==='victory'&&Number.isFinite(row.finish_roll_total)?` · Final total ${row.finish_roll_total}`:''}`));
    return item;
  }));
  ui['stage-label'].hidden=setup;
  ui['stage-label'].textContent=complete?'Complete':`Step ${Math.min(state.turn+1,state.max_turns)} of ${state.max_turns}`;
  ui['stage-label'].setAttribute('aria-label',complete?'Adventure complete':`Adventure step ${Math.min(state.turn+1,state.max_turns)} of ${state.max_turns}`);
  ui['hero-status'].hidden=!player;
  ui['hero-class'].textContent=player?(heroChosen?`${player.name} · ${player.hero_name}`:player.name):'';
  ui['hero-status'].setAttribute('aria-label',player?`${player.name}${heroChosen?`, ${player.hero_name}`:', choosing a hero'}`:'Active hero');
  ui['party-health'].hidden=!solo||!player;
  const maxHp=Math.max(1,Number(player?.max_hp??state.max_hp)||3),hp=Math.max(0,Math.min(maxHp,Number(player?.hp??state.hp)||0));
  ui['hp-value'].textContent=`HP ${hp} / ${maxHp}`;
  ui['party-health'].title=`${player?.name||'This hero'}’s health. A setback costs 1 HP; at 0, this hero retreats.`;
  ui['hp-meter'].setAttribute('aria-label',`${player?.name||'Active hero'} hit points`);
  ui['hp-meter'].setAttribute('aria-valuenow',hp);ui['hp-meter'].setAttribute('aria-valuemax',maxHp);
  ui['hp-meter'].classList.toggle('low',hp<=1);ui['hp-fill'].style.width=`${100*hp/maxHp}%`;
  const showSpell=heroChosen&&player.hero==='wizard'&&!setup;
  ui['spell-status'].hidden=!showSpell;
  ui['spell-status'].textContent=showSpell?(player.spells_left>0?'1 spell left':'Spell spent'):'';
  ui['spell-status'].classList.toggle('spent',showSpell&&player.spells_left<1);
  if(!die.running) { const roll=visibleRoll();die.reset(roll?roll.d20:null);renderDice(roll); }
  ui['ending'].hidden=!complete||state.busy;ui['action-area'].hidden=complete&&!state.busy;
  ui['action-heading'].textContent=setup?'Choose a hero':state.pending_check?`${player?.name||'Your hero'}, roll the D20`:`${player?.name||'Your hero'}’s turn`;
  ui['round-progress'].hidden=setup||complete||state.players.length<2;
  ui['round-progress'].textContent='Your roll moves only your hero. The next player goes after each roll.';
  ui['acting-label'].textContent='Choose for';
  ui['active-player'].setAttribute('aria-label',setup?'Player choosing a hero':'Current player');
  ui['choices'].hidden=setup||Boolean(state.pending_check);ui['action-form'].hidden=setup;
  renderPendingCheck();
  document.querySelector('.page-shell').classList.toggle('is-setup',setup);
  renderTimer();
}
// Security claims come only from server evidence. A configured sandbox or an
// ordinary HTTP error must never be presented as a verified policy denial.
function securityOutcome(evidence) {
  if(evidence?.mode==='native'||evidence?.status==='inactive') return 'inactive';
  const verified=evidence?.mode==='openshell'&&evidence?.status==='blocked'&&
    evidence.http_status===403&&evidence.synthetic===true&&
    evidence.capability==='robot_control'&&/^[a-f0-9]{32}$/.test(evidence.probe_id||'');
  return verified?'blocked':'unverified';
}
function securityLabel(outcome) {
  return ({inactive:'Not enabled',blocked:'Probe blocked',unverified:'Unverified'})[outcome];
}
function securityEvidence(evidence) {
  const outcome=securityOutcome(evidence),body=element('div','security-evidence-body');
  body.dataset.outcome=outcome;
  body.append(element('p','security-probe-label','Harmless policy probe'));
  const fallback=outcome==='inactive'?'This app is running without OpenShell. No policy probe was sent.':
    outcome==='blocked'?'OpenShell denied the unlisted bridge path. No motor command was sent.':
    'This probe did not verify an OpenShell policy denial.';
  body.append(element('p','security-reason',evidence.reason||fallback));
  // Only verified evidence exposes an HTTP denial, policy name and probe ID.
  if(outcome==='blocked') {
    const facts=element('dl','security-facts');
    for(const [label,value] of [['Result','HTTP 403'],['Request',`${evidence.method} ${evidence.target}`],['Policy',evidence.policy],['Probe ID',evidence.probe_id]]) {
      facts.append(element('dt','',label),element('dd','',value));
    }
    body.append(facts);
  }
  return body;
}
function securityDisclosure(evidence) {
  const details=element('details','security-disclosure');
  details.dataset.outcome=securityOutcome(evidence);
  details.append(element('summary','',`OpenShell · ${securityLabel(details.dataset.outcome)}`),securityEvidence(evidence));
  return details;
}
function renderEngine() {
  const model=state&&state.model;
  const mode=disconnected?'offline':model&&model.available?'online':model?'fallback':'';
  ui['engine-status'].className=`engine-status ${mode}`;
  ui['engine-label'].textContent=disconnected?'Disconnected':mode==='online'?'Dungeon Master ready':mode==='fallback'?'Dungeon Master unavailable':'Connecting';
  ui['engine-status'].title=disconnected?'Reconnect to the table':model?`${model.name} · ${model.available?'Hermes ready':'Hermes unavailable'}`:'Connecting';
  ui['runtime-agent'].textContent=disconnected?'Hermes Agent disconnected':mode==='online'?'Powered by Hermes Agent':mode==='fallback'?'Hermes Agent unavailable':'Hermes Agent';
  ui['runtime-model'].textContent=model?.name||'Connecting to model…';
  const speechStatus=byId('speech-status');
  const speechUnavailable=Boolean(state?.speech?.enabled&&state.speech.available===false);
  speechStatus.hidden=!speechUnavailable;
  speechStatus.textContent=speechUnavailable?'Reachy voice is unavailable. You can continue in chat.':'';
  speechStatus.title=speechUnavailable?(state.speech.error||''):'';
}
function renderControls() {
  const busy=requestPending||Boolean(state&&state.busy)||die.running;
  const disabled=!state||busy||disconnected||state.status==='complete';
  const setup=state?.status==='setup',player=state?activePlayer():null;
  const actionDisabled=disabled||setup||!playerCanAct(player)||!playerOwnsTurn(player);
  ui['waiting'].hidden=!busy;
  const waitingText=ui['waiting'].querySelector('.waiting-text');
  if(waitingText) waitingText.textContent=die.running?'Rolling the dice…':pendingKind==='hero'?'Choosing your hero…':pendingKind==='reset'?'Starting your adventure…':state?.busy_phase==='narrating'?'Describing the outcome…':'Dungeon Master is replying…';
  ui['choices'].querySelectorAll('button').forEach(button=>{button.disabled=actionDisabled||button.dataset.unavailable==='true';});
  ui['hero-choices'].querySelectorAll('button').forEach(button=>{button.disabled=disabled||!setup||Boolean(player?.hero);});
  ui['action-text'].disabled=actionDisabled;
  const canRoll=!actionDisabled&&state?.pending_check&&String(state.pending_check.player_id)===String(player?.id);
  ui['roll-check-button'].disabled=!canRoll;
  ui['dice-roll-button'].hidden=!state?.pending_check;
  ui['dice-roll-button'].disabled=!canRoll;
  const rollLabel=`Roll the big D20 for ${player?.name||'your hero'}`;
  ui['dice-roll-button'].setAttribute('aria-label',rollLabel);
  ui['dice-roll-button'].title=rollLabel;
  ui['active-player'].disabled=!setup||busy||disconnected;
  ui['adventure-map'].querySelectorAll('.map-mini').forEach(button=>{button.disabled=disabled||!setup;});
  const hasCustomAction=Boolean(ui['action-text'].value.trim());
  ui['send-button'].disabled=actionDisabled||!hasCustomAction;
  // Reset can interrupt narration, but two reset clicks must remain one request.
  const resetting=requestPending&&pendingKind==='reset';
  [ui['new-adventure'],ui['reset-top'],ui['play-again']].forEach(button=>{button.disabled=resetting;});
  document.querySelector('.acting-as').hidden=!setup||state.players.length<2;
}
function renderTimer() {
  if(!state) { ui['elapsed'].textContent='0:00';return; }
  const running=(state.status==='active'||state.busy)&&state.timer_started!==false;
  const seconds=Math.max(0,Math.floor((Number(state.elapsed_seconds)||0)+(running?(performance.now()-receivedAt)/1000:0)));
  ui['elapsed'].textContent=`${Math.floor(seconds/60)}:${String(seconds%60).padStart(2,'0')}`;
}
function schedulePoll() {
  clearTimeout(pollTimer);
  if(state&&!requestPending&&!disconnected) pollTimer=setTimeout(()=>refreshState(generation),state.busy?1000:2500);
}
function applyState(next) {
  if(retiredSession(next)) {schedulePoll();return;}
  if(state&&next.session_id===state.session_id&&next.revision<state.revision) { schedulePoll();return; }
  if(currentSession&&currentSession!==next.session_id) retiredSessions.set(currentSession,performance.now()+60000);
  currentSession=next.session_id;
  const changed=!state||next.session_id!==state.session_id||next.revision!==state.revision||next.busy!==state.busy||next.busy_phase!==state.busy_phase;
  if(!state||next.session_id!==state.session_id) {
    ui['active-player'].value='';initializedPlayers=false;
    ui['action-text'].value='';ui['action-text'].style.height='';
  }
  state=next;receivedAt=performance.now();disconnected=false;
  if(changed) {renderMessages();renderPlayers();renderChoices();renderStatus();} else renderTimer();
  renderEngine();renderControls();schedulePoll();
}
async function presentState(next,token) {
  if(token!==generation||retiredSession(next)) return;
  if(state&&next.session_id===state.session_id&&next.revision<state.revision) return;
  const sameSession=state&&next.session_id===state.session_id;
  const freshRoll=sameSession&&next.last_roll&&rollIdentity(next.last_roll)!==rollIdentity(state.last_roll);
  if(freshRoll) {
    if(!die.running) {die.start();renderDice(null,true);renderControls();}
    const landed=await die.settle(next.last_roll.d20);
    if(!landed||token!==generation) return;
  } else if(!sameSession||die.running) {
    // A rejected/cancelled check has no new roll to settle. Clear its optimistic
    // spin so the latest table can be used again.
    die.reset(next.pending_check?null:next.last_roll?.d20??null);
  }
  if(token===generation) applyState(next);
}
async function refreshState(token=generation) {
  const sequence=++stateReadSequence;
  try {
    const next=await api('/api/state');
    if(token!==generation||sequence!==stateReadSequence) return;
    clearError();await presentState(next,token);
  } catch(error) {
    if(token!==generation||sequence!==stateReadSequence) return;
    disconnected=true;showError('Connection lost. Reconnect to see the latest adventure.');renderEngine();renderControls();
  }
}
// Observe accepted messages and server rolls while Hermes is still working.
// This reveals the die promptly without rolling again or inventing a result.
async function observePendingRoll(token,session,previousRoll) {
  if(token!==generation||!requestPending) return;
  try {
    const next=await api('/api/state');
    if(token!==generation||!requestPending) return;
    if(retiredSession(next)) return;
    if(next.session_id!==session) {
      ++generation;requestPending=false;pendingKind='';die.reset();applyState(next);return;
    }
    if(next.last_roll&&rollIdentity(next.last_roll)!==previousRoll) {await presentState(next,token);return;}
    // Keep the accepted message, busy phase and revision current while the
    // agent decides. A reset can then interrupt this request safely.
    applyState(next);
  } catch(_) { /* The action response remains authoritative if observation fails. */ }
  if(token===generation&&requestPending) pendingRollTimer=setTimeout(()=>observePendingRoll(token,session,previousRoll),350);
}
async function chooseHero(heroId) {
  const player=activePlayer();
  if(!state||state.status!=='setup'||!player||player.hero||requestPending||state.busy||disconnected) return;
  const token=++generation;clearTimeout(pollTimer);
  const request={session_id:state.session_id,revision:state.revision,player_id:player.id,hero_id:heroId};
  requestPending=true;pendingKind='hero';clearError();renderControls();
  try {
    const next=await api('/api/hero',request);
    if(token!==generation) return;
    requestPending=false;pendingKind='';
    const nextPlayer=(next.players||[]).find(candidate=>!candidate.hero);
    if(next.status==='setup'&&nextPlayer) ui['active-player'].value=String(nextPlayer.id);
    applyState(next);
  } catch(error) {
    if(token!==generation) return;
    requestPending=false;pendingKind='';
    if(error.status===409) {
      await refreshState(token);if(token!==generation)return;
      showError('The players have changed. Check your hero selection.');
    } else if(error.state) {applyState(error.state);showError(error.message);}
    else {disconnected=!error.status;showError(error.name==='AbortError'?'Choosing your hero took too long. Reconnect to check your hero.':error.message);}
    renderEngine();renderControls();schedulePoll();
  }
}
async function submitMessage(text) {
  text=String(text||'').trim();
  if(!text) return;
  return submitPlan('/api/message',{text},text);
}
async function submitSuggestion(actionId) {
  if(!actionId||state?.pending_check) return;
  return submitPlan('/api/suggestion',{action_id:actionId});
}
async function submitPlan(path,plan,composerText=null) {
  if(!state||requestPending||state.busy||state.status!=='active'||disconnected||die.running||!playerCanAct(activePlayer())||!playerOwnsTurn(activePlayer())) return;
  const token=++generation;clearTimeout(pollTimer);clearTimeout(pendingRollTimer);
  const request={session_id:state.session_id,revision:state.revision,player_id:ui['active-player'].value,...plan};
  const previousRoll=rollIdentity(state.last_roll);
  requestPending=true;pendingKind='message';clearError();renderControls();
  const response=api(path,request);
  // Hermes may choose the dice tool for any chat message. Observe its committed
  // result while narration runs; the browser never interprets a roll request.
  if(path==='/api/message') pendingRollTimer=setTimeout(()=>observePendingRoll(token,request.session_id,previousRoll),180);
  try {
    const next=await response;
    if(token!==generation) return;
    clearTimeout(pendingRollTimer);
    await presentState(next,token);
    if(token!==generation) return;
    requestPending=false;pendingKind='';
    if(composerText!==null&&ui['action-text'].value.trim()===composerText) {ui['action-text'].value='';ui['action-text'].style.height='';}
    renderControls();schedulePoll();
  } catch(error) {
    await handleInteractionError(error,token,'The reply took too long. Reconnect to read the Dungeon Master’s response.');
  }
}
async function rollCheck() {
  const check=state?.pending_check,player=activePlayer();
  if(!check||requestPending||state.busy||state.status!=='active'||disconnected||die.running||!playerCanAct(player)||!playerOwnsTurn(player)||String(check.player_id)!==String(player.id)) return;
  const token=++generation;clearTimeout(pollTimer);clearTimeout(pendingRollTimer);
  const request={session_id:state.session_id,revision:state.revision,player_id:player.id,check_id:check.id};
  const previousRoll=rollIdentity(state.last_roll);
  requestPending=true;pendingKind='roll';clearError();die.start();renderDice(null,true);renderControls();
  const response=api('/api/roll',request);
  pendingRollTimer=setTimeout(()=>observePendingRoll(token,request.session_id,previousRoll),180);
  try {
    const next=await response;
    if(token!==generation) return;
    clearTimeout(pendingRollTimer);
    await presentState(next,token);
    if(token!==generation) return;
    requestPending=false;pendingKind='';renderControls();schedulePoll();
  } catch(error) {
    await handleInteractionError(error,token,'The reply took too long. Reconnect to see the roll result.');
  }
}
async function handleInteractionError(error,token,timeoutMessage) {
  if(token!==generation) return;
  clearTimeout(pendingRollTimer);requestPending=false;pendingKind='';
  if(error.status===409) {
    // Another tab may have confirmed this same check. Keep the current spin and
    // settle it on that result rather than showing a second roll animation.
    if(error.state) await presentState(error.state,token);else await refreshState(token);
    if(token!==generation)return;
    showError('The table has changed. Check the latest reply before continuing.');
  } else if(error.state) {
    await presentState(error.state,token);if(token!==generation)return;
    showError(error.message);
  } else {
    const roll=visibleRoll();die.reset(roll?roll.d20:null);renderDice(roll);
    disconnected=!error.status;showError(error.name==='AbortError'?timeoutMessage:error.message);
  }
  renderEngine();renderControls();schedulePoll();
}
async function newAdventure(startIntro=false) {
  if(requestPending&&pendingKind==='reset') return;
  const previous=state;
  adventureMap.reset();
  const token=++generation;clearTimeout(pollTimer);clearTimeout(pendingRollTimer);die.reset();renderDice(null);
  const names=Array.from(ui['name-fields'].querySelectorAll('input'),input=>input.value.trim());
  names.forEach((name,index)=>{savedNames[index]=name;});
  const players=Number(ui['player-count'].value);
  state=null;requestPending=true;pendingKind='reset';disconnected=false;renderedMessages='';clearError();
  ui['action-text'].value='';ui['action-text'].style.height='';ui['chat-feed'].replaceChildren(element('div','empty-feed','Starting a new adventure…'));
  ui['ending'].hidden=true;ui['action-area'].hidden=false;ui['choices'].replaceChildren();ui['active-player'].replaceChildren();ui['pending-check'].hidden=true;
  ui['hero-status'].hidden=true;ui['spell-status'].hidden=true;ui['stage-label'].hidden=true;ui['party-rule'].hidden=true;
  ui['hp-value'].textContent='HP — / —';ui['party-health'].hidden=true;
  ui['hero-roster'].replaceChildren();ui['hero-roster'].hidden=true;ui['standings'].replaceChildren();
  ui['hero-choices'].replaceChildren();ui['hero-choices'].hidden=true;ui['hero-selection-note'].hidden=true;ui['action-form'].hidden=true;
  document.querySelectorAll('details[open]').forEach(details=>{details.open=false;});renderTimer();renderEngine();renderControls();
  try {
    const guard=previous?{session_id:previous.session_id,revision:previous.revision}:{};
    const next=await api('/api/new',{players,names,start_intro:startIntro,...guard});if(token!==generation)return;
    requestPending=false;pendingKind='';applyState(next);
  } catch(error) {
    if(token!==generation)return;
    requestPending=false;pendingKind='';
    if(error.state) {
      applyState(error.state);
      showError(error.status===409?'The table has changed. Review the current adventure before starting another.':error.message);
    } else {
      disconnected=true;showError('Could not start the adventure. Reconnect and try again.');
    }
    renderEngine();renderControls();schedulePoll();
  }
}
ui['adventure-map'].addEventListener('hero-select',event=>{
  if(!state||requestPending||state.busy||die.running||disconnected) return;
  const player=(state.players||[]).find(candidate=>String(candidate.id)===String(event.detail?.playerId));
  if(!player||!playerCanAct(player)) return;
  if(state.status!=='setup') return;
  ui['active-player'].value=String(player.id);
  renderChoices();renderStatus();renderControls();
});
ui['active-player'].addEventListener('change',()=>{
  if(!state) return;
  if(state.status!=='setup') {renderPlayers();return;}
  renderPlayers();renderChoices();renderStatus();renderControls();
});
ui['player-count'].addEventListener('change',updateNames);
ui['new-adventure'].addEventListener('click',()=>newAdventure(true));
ui['reset-top'].addEventListener('click',()=>newAdventure());
ui['play-again'].addEventListener('click',()=>newAdventure());
ui['retry-button'].addEventListener('click',()=>refreshState(generation));
ui['action-text'].addEventListener('input',()=>{
  ui['action-text'].style.height='auto';
  ui['action-text'].style.height=`${Math.min(ui['action-text'].scrollHeight,100)}px`;
  renderControls();
});
ui['action-form'].addEventListener('submit',event=>{event.preventDefault();const text=ui['action-text'].value.trim();if(text)submitMessage(text);});
ui['roll-check-button'].addEventListener('click',rollCheck);
ui['dice-roll-button'].addEventListener('click',rollCheck);
ui['action-text'].addEventListener('keydown',event=>{if(event.key==='Enter'&&!event.shiftKey&&!event.isComposing){event.preventDefault();ui['action-form'].requestSubmit();}});
updateNames();renderControls();renderDice(null);setInterval(renderTimer,500);refreshState();


// Speaker settings stay independent of the current adventure and model requests.
(() => {
  const control=byId('volume-control'),slider=byId('reachy-volume');
  const value=byId('volume-value'),message=byId('volume-message');
  const speakers=byId('speaker-output'),refresh=byId('speaker-refresh');
  const speakerControls=byId('speaker-controls'),hint=byId('speaker-hint'),empty=byId('speaker-empty');
  let selected='reachy',legacy=false,available=false,loading=false,switching=false;
  let saving=false,queued=null,editing=false,readSequence=0,lastVolume=null,discoveryError='';
  function showVolume(volume) {
    slider.value=String(volume);
    value.textContent=volume===0?'Muted':`${volume}%`;
    slider.setAttribute('aria-valuetext',volume===0?'Muted':`${volume} percent`);
  }
  function showMessage(text='') { message.textContent=text;message.hidden=!text; }
  function controls() {
    slider.disabled=loading||switching||!available;
    speakers.disabled=loading||switching||saving||legacy;
    refresh.disabled=loading||switching||saving;
    control.setAttribute('aria-busy',String(loading||switching||saving));
  }
  function acceptAudio(audio) {
    available=audio.available===true&&Number.isFinite(audio.volume)&&audio.volume>=0&&audio.volume<=100;
    if(available) {
      lastVolume=audio.muted?0:audio.volume;
      showVolume(lastVolume);showMessage([audio.error,discoveryError].filter(Boolean).join(' '));
    } else {
      lastVolume=null;value.textContent='—';
      showMessage([audio.error,discoveryError].filter(Boolean).join(' ')||'Check the selected speaker’s connection, then refresh speakers.');
    }
  }
  function acceptOutputs(audio) {
    if((audio.selected!==null&&(typeof audio.selected!=='string'||!audio.selected))||!Array.isArray(audio.outputs)) throw new Error('Invalid speaker list');
    const previousLabel=speakers.selectedOptions[0]?.textContent;
    const outputs=audio.outputs.filter(item=>item&&typeof item.id==='string'&&item.id&&typeof item.label==='string');
    empty.hidden=outputs.some(item=>item.id!=='reachy');
    if(audio.selected!==null&&!outputs.some(item=>item.id===audio.selected)) {
      const label=audio.selected===selected&&previousLabel?previousLabel:'Selected speaker';
      outputs.push({id:audio.selected,label:label.endsWith(' (unavailable)')?label:`${label} (unavailable)`});
    }
    const options=document.createDocumentFragment();
    if(audio.selected===null) {
      const placeholder=document.createElement('option');
      placeholder.value='';placeholder.textContent='Choose a speaker';placeholder.disabled=true;options.append(placeholder);
    }
    for(const output of outputs) {
      const option=document.createElement('option');
      option.value=output.id;option.textContent=output.label;options.append(option);
    }
    selected=audio.selected??'';speakers.replaceChildren(options);speakers.value=selected;
    speakers.title=speakers.selectedOptions[0]?.textContent||'';
    legacy=false;speakerControls.hidden=false;hint.hidden=false;
    discoveryError=typeof audio.discovery_error==='string'?audio.discovery_error:'';
    acceptAudio({...audio,available:audio.selected!==null&&audio.available});
  }
  async function refreshSound() {
    if(saving||switching||loading||editing||document.activeElement===speakers) return;
    const sequence=++readSequence;loading=true;controls();
    try {
      let audio;
      try { audio=await api('/api/audio/outputs'); }
      catch(error) {
        if(error.status!==404) throw error;
        // Older deployments still have a useful volume control.
        audio=await api('/api/audio');legacy=true;
      }
      if(sequence!==readSequence) return;
      if(legacy&&!Array.isArray(audio.outputs)) {
        speakerControls.hidden=true;hint.hidden=true;discoveryError='';acceptAudio(audio);
      } else acceptOutputs(audio);
    } catch(_) {
      if(sequence===readSequence) {
        available=false;
        showMessage('Could not read the speakers. Reopen Sound or refresh speakers to retry.');
      }
    } finally {
      if(sequence===readSequence) {loading=false;controls();}
    }
  }
  async function selectSpeaker(next) {
    if(saving||switching||loading||!next||next===selected) return;
    const previous=selected;
    ++readSequence;switching=true;controls();showMessage();
    try {
      acceptOutputs(await api('/api/audio/outputs',{output_id:next}));
    } catch(error) {
      speakers.value=previous;
      showMessage(error.status===503?'Speaker unavailable. Check its connection and refresh speakers.':'Speaker did not change. Refresh speakers and try again.');
    } finally {switching=false;controls();}
  }
  async function saveVolume(volume) {
    queued=volume;++readSequence;
    if(saving) return;
    saving=true;controls();
    let resync=false;
    const output=selected;
    while(queued!==null) {
      const next=queued;queued=null;
      try {
        const audio=await api('/api/audio',legacy?{volume:next}:{volume:next,output_id:output});
        if(queued===null&&!editing) acceptAudio(audio);
      } catch(error) {
        if(error.status===409) {queued=null;resync=true;break;}
        if(queued===null) {
          if(lastVolume!==null&&!editing) showVolume(lastVolume);
          showMessage(error.status===503?'Check the selected speaker’s connection.':'Volume did not change. Try the slider again.');
        }
      }
    }
    saving=false;controls();
    if(resync) {
      // A different tab selected another device: fetch its state before any write.
      if(document.activeElement===speakers) speakers.blur();
      await refreshSound();
    }
  }
  speakers.addEventListener('change',()=>selectSpeaker(speakers.value));
  refresh.addEventListener('click',()=>refreshSound());
  slider.addEventListener('input',()=>{editing=true;showVolume(Number(slider.value));showMessage();});
  slider.addEventListener('change',()=>{editing=false;saveVolume(Number(slider.value));});
  slider.addEventListener('blur',()=>{editing=false;});
  control.addEventListener('toggle',()=>{if(control.open) refreshSound();});
  document.addEventListener('pointerdown',event=>{if(!control.contains(event.target)) control.open=false;});
  control.addEventListener('keydown',event=>{if(event.key==='Escape') {control.open=false;control.querySelector('summary').focus();}});
  setInterval(()=>{if(control.open&&!document.hidden) refreshSound();},5000);
  refreshSound();
})();
