import subprocess, json
h=open('/private/tmp/claude-501/s/718597313645/scratchpad/mockups/mc-start-page-mockups.html').read()
test=r'''
window.onerror=(m,s,l,c,e)=>{(window.ERR=window.ERR||[]).push(m+'@'+l)};
init();
setTimeout(()=>{
 cancelAnimationFrame(raf); window.requestAnimationFrame=()=>0;
 let falls=0; const _resp=respawn; respawn=(e,n)=>{ if(e===player) falls++; _resp(e,n); };
 const res=[];
 for (const w of [256, 74]) for (const loc of ['meadow','island','camp','field']) {
   S.loc=loc; S.weather='clear'; W=w; resetWeather(); applyScene(true); cancelAnimationFrame(raf);
   clock=0; lastInput=-1e9; autoT=0; falls=0;
   let dogOff=0, off=0, maxStuck=0, run=0, lastX=player.x, maxDog=0, dogFar=0, minX=1e9, maxX=-1e9, turns=0, prevDir=autoDir, steps=180*60;
   for (let i=0;i<steps;i++){
     update(1/60);
     const sx=player.x-camX; if (sx-4<0 || sx+4>W) off++;
     const pausing = autoT%14>11 && player.vx===0;
     if (!pausing && Math.abs(player.x-lastX)<0.05) run+=1/60; else run=0;
     lastX=player.x; maxStuck=Math.max(maxStuck,run);
     const dd=Math.hypot(player.x-dog.x, player.y-dog.y); maxDog=Math.max(maxDog,dd); if(dd>48) dogFar++;
     const dsx=dog.x-camX; if (dsx<-6||dsx>W+6) dogOff++; 
     if (autoDir!==prevDir){turns++;prevDir=autoDir;}
     minX=Math.min(minX,player.x); maxX=Math.max(maxX,player.x);
   }
   // dog on screen at the end too
   res.push({w,loc,offscreenFrames:off,dogOffscreenFrames:dogOff,maxStuckSec:+maxStuck.toFixed(2),maxDogPx:Math.round(maxDog),dogBeyond3BlocksFrames:dogFar,falls,turns,travelledBlocks:Math.round((maxX-minX)/16)});
 }
 const p=document.createElement('pre');p.id='T';p.textContent=JSON.stringify({res,ERR:window.ERR||[]});document.body.appendChild(p);
},300);
'''
open('/private/tmp/claude-501/s/718597313645/scratchpad/at.html','w').write(h.replace('\ninit();\n</script>','\n'+test+'\n</script>'))
out=subprocess.run(["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome","--headless=new","--disable-gpu","--virtual-time-budget=60000","--dump-dom","file:///private/tmp/claude-501/s/718597313645/scratchpad/at.html?closed=1"],capture_output=True,text=True,timeout=300).stdout
import re
m=re.search(r'<pre id="T">(.*?)</pre>',out,re.S)
d=json.loads(m.group(1).replace('&quot;','"'))
for r in d['res']: print(r)
print('ERR',d['ERR'])
