(()=>{
const still=matchMedia('(prefers-reduced-motion: reduce)').matches;
const FR=document.documentElement.lang=='fr',LOC=FR?'fr-FR':'en-US';
const $=id=>document.getElementById(id),$$=s=>[...document.querySelectorAll(s)];
const sqrt=Math.sqrt,abs=Math.abs,max=Math.max,min=Math.min,sin=Math.sin,cos=Math.cos,cl=(v,a,b)=>v<a?a:v>b?b:v;

/* ---------- lumière à travers du verre cannelé ---------- */
const PRESETS={
 night:[{x:.18,y:.12,r:.55,c:'rgba(40,80,255,.95)',s:.13,a:.08,p:0},{x:.42,y:.02,r:.35,c:'rgba(120,150,255,.55)',s:.21,a:.1,p:2},{x:.72,y:.55,r:.28,c:'rgba(255,128,40,.55)',s:.17,a:.06,p:4,m:.35},{x:.9,y:.95,r:.4,c:'rgba(20,40,170,.6)',s:.09,a:.07,p:1},{x:.55,y:.75,r:.2,c:'rgba(255,190,120,.25)',s:.3,a:.12,p:3,m:.2}],
 ember:[{x:.2,y:.4,r:.6,c:'rgba(255,120,30,.9)',s:.15,a:.1,p:1},{x:.75,y:.2,r:.55,c:'rgba(47,85,255,.95)',s:.12,a:.1,p:3},{x:.5,y:1,r:.45,c:'rgba(255,200,140,.35)',s:.2,a:.1,p:0}],
 deep:[{x:.8,y:.1,r:.6,c:'rgba(30,60,230,.9)',s:.1,a:.08,p:2},{x:.15,y:.9,r:.45,c:'rgba(255,110,30,.6)',s:.14,a:.08,p:0,m:.3},{x:.5,y:.4,r:.25,c:'rgba(180,200,255,.35)',s:.22,a:.12,p:1,m:.2}],
 europe:[{x:.25,y:.35,r:.6,c:'rgba(20,50,220,.95)',s:.1,a:.08,p:0},{x:.8,y:.7,r:.5,c:'rgba(10,30,160,.8)',s:.12,a:.07,p:2},{x:.6,y:.3,r:.22,c:'rgba(255,204,0,.6)',s:.18,a:.1,p:1,m:.3},{x:.35,y:.8,r:.16,c:'rgba(255,214,60,.45)',s:.24,a:.12,p:3,m:.2}],
 sodium:[{x:.3,y:.2,r:.5,c:'rgba(255,140,40,.85)',s:.12,a:.1,p:0,m:.3},{x:.8,y:.8,r:.5,c:'rgba(255,90,20,.5)',s:.1,a:.08,p:2},{x:.6,y:.1,r:.3,c:'rgba(255,220,170,.35)',s:.2,a:.1,p:1}]};
function glass(cv){
 const blobs=PRESETS[cv.dataset.preset||'night'],vig=cv.dataset.vignette!=null;
 const g=cv.getContext('2d'),off=document.createElement('canvas'),o=off.getContext('2d'),mid=document.createElement('canvas'),m=mid.getContext('2d');
 off.width=320;off.height=200;let W=0,H=0,vis=true;const mouse={x:.6,y:.4,tx:.6,ty:.4};
 function size(){const r=cv.getBoundingClientRect(),d=min(1.5,devicePixelRatio||1);W=cv.width=Math.max(1,Math.round(r.width*d));H=cv.height=Math.max(1,Math.round(r.height*d));mid.width=W;mid.height=H}
 size();addEventListener('resize',size);
 cv.parentElement.addEventListener('pointermove',e=>{const r=cv.getBoundingClientRect();mouse.tx=(e.clientX-r.left)/r.width;mouse.ty=(e.clientY-r.top)/r.height});
 new IntersectionObserver(([en])=>{const was=vis;vis=en.isIntersecting;if(vis&&!was&&!still)requestAnimationFrame(frame)}).observe(cv);
 function frame(t){t/=1000;mouse.x+=(mouse.tx-mouse.x)*.04;mouse.y+=(mouse.ty-mouse.y)*.04;
  o.globalCompositeOperation='source-over';o.fillStyle='#000';o.fillRect(0,0,320,200);o.globalCompositeOperation='lighter';
  for(const b of blobs){const x=(b.x+sin(t*b.s+b.p)*b.a+(b.m?(mouse.x-.5)*b.m:0))*320,y=(b.y+cos(t*b.s*.8+b.p)*b.a*.7+(b.m?(mouse.y-.5)*b.m:0))*200,r=b.r*320;
   const gr=o.createRadialGradient(x,y,0,x,y,r);gr.addColorStop(0,b.c);gr.addColorStop(1,'rgba(0,0,0,0)');o.fillStyle=gr;o.fillRect(0,0,320,200)}
  const fw=Math.max(14,Math.round(W/46));m.clearRect(0,0,W,H);m.imageSmoothingQuality=g.imageSmoothingQuality='high';
  for(let x=0,i=0;x<W;x+=fw,i++){const sx=(x/W)*320,sw=fw/W*320;m.drawImage(off,sx+sw*.35+sin(i*1.7)*2.4,0,sw*.45,200,x,0,fw+1,H)}
  g.clearRect(0,0,W,H);g.drawImage(mid,0,0);
  g.globalAlpha=.22;for(let x=0;x<W;x+=fw){const gr=g.createLinearGradient(x,0,x+fw,0);gr.addColorStop(0,'rgba(255,255,255,.25)');gr.addColorStop(.5,'rgba(0,0,0,0)');gr.addColorStop(1,'rgba(0,0,0,.6)');g.fillStyle=gr;g.fillRect(x,0,fw,H)}g.globalAlpha=1;
  if(vig){const v=g.createLinearGradient(0,0,0,H);v.addColorStop(0,'rgba(0,0,0,0)');v.addColorStop(.6,'rgba(0,0,0,.15)');v.addColorStop(1,'rgba(0,0,0,.9)');g.fillStyle=v;g.fillRect(0,0,W,H)}
  if(!still&&vis)requestAnimationFrame(frame)}
 requestAnimationFrame(frame);
}
$$('canvas.glass').forEach(glass);

/* grain */
{const c=document.createElement('canvas'),x=c.getContext('2d');c.width=c.height=256;const im=x.createImageData(256,256);for(let i=0;i<im.data.length;i+=4){const v=Math.random()*255;im.data[i]=im.data[i+1]=im.data[i+2]=v;im.data[i+3]=255}x.putImageData(im,0,0);
 $$('canvas.grain').forEach(g=>{g.width=g.height=256;g.getContext('2d').drawImage(c,0,0)})}
/* ---------- objets chromés : rendu par lancer de rayons ---------- */
const len2=(a,b)=>sqrt(a*a+b*b),len3=(a,b,c)=>sqrt(a*a+b*b+c*c);
function rbox(px,py,pz,bx,by,bz,r){const qx=abs(px)-bx+r,qy=abs(py)-by+r,qz=abs(pz)-bz+r;return len3(max(qx,0),max(qy,0),max(qz,0))+min(max(qx,max(qy,qz)),0)-r}
// arche de hangar épaisse, porte évidée, avion en creux sur la façade
function hangarSDF(x,y,z){
 const R=1,yy=y+.45;
 const shell=len2(x,yy)-R;let solid=max(max(shell,-yy),abs(z)-.32);
 solid=max(solid,-rbox(x,yy-.32,z,.42,.34,1,.06));
 // avion gravé dans la façade
 const px=x,py=yy-.68,pz=z-.32;let pl=min(rbox(px,py,pz,.03,.16,.05,.02),rbox(px,py+.01,pz,.22,.025,.05,.015));pl=min(pl,rbox(px,py-.13,pz,.08,.02,.05,.01));
 solid=max(solid,-pl);
 return solid}
function cubeSDF(x,y,z){return rbox(x,y,z,.62,.62,.62,.2)}
function env(dx,dy,dz){ // studio : ciel clair, horizon sombre, sol bleu, une source orange
 const h=dy;let c;
 if(h>-.12){const t=Math.pow(cl((h+.12)/1.12,0,1),.6);c=[.42+.58*t,.44+.56*t,.5+.5*t]}else{const t=Math.pow(cl((-h-.12)/.88,0,1),.5);c=[.04+.04*t,.07+.12*t,.16+.45*t]}
 const band=Math.exp(-Math.pow((h+.12)/.025,2));c=c.map(v=>v*(1-band*.85));
 const sx=Math.exp(-(Math.pow(dx-.7,2)+Math.pow(dy-.2,2)+Math.pow(dz-.2,2))*8);c=[c[0]+sx*1.2,c[1]+sx*.55,c[2]+sx*.15];
 const sb=Math.exp(-(Math.pow(dx+.8,2)+Math.pow(dy-.3,2))*6);c=[c[0]+sb*.2,c[1]+sb*.35,c[2]+sb*1.1];
 return c}
function chrome(sdf,w,h,yaw,pitch,zoom){
 const out=new ImageData(w,h),cy=cos(yaw),sy=sin(yaw),cp=cos(pitch),sp=sin(pitch);
 const rot=(x,y,z)=>{const x1=x*cy+z*sy,z1=-x*sy+z*cy;return[x1,y*cp-z1*sp,y*sp+z1*cp]};
 const f=(x,y,z)=>{const p=rot(x,y,z);return sdf(p[0],p[1],p[2])};
 const eye=[0,0,4.2];
 for(let j=0;j<h;j++)for(let i=0;i<w;i++){
  let acc=[0,0,0],a=0;
  for(const [ox,oy] of [[.25,.25],[.75,.75]]){
   const u=((i+ox)/w-.5)*2*(w/h)/zoom,v=-((j+oy)/h-.5)*2/zoom;let d=[u,v,-2.6];const dl=len3(...d);d=d.map(q=>q/dl);
   let t=2,hit=false;for(let n=0;n<70;n++){const hd=f(eye[0]+d[0]*t,eye[1]+d[1]*t,eye[2]+d[2]*t);if(hd<.001){hit=true;break}t+=hd;if(t>7)break}
   if(!hit)continue;const x=eye[0]+d[0]*t,y=eye[1]+d[1]*t,z=eye[2]+d[2]*t,e=.001;
   let nx=f(x+e,y,z)-f(x-e,y,z),ny=f(x,y+e,z)-f(x,y-e,z),nz=f(x,y,z+e)-f(x,y,z-e);const nl=len3(nx,ny,nz);nx/=nl;ny/=nl;nz/=nl;
   const dn=d[0]*nx+d[1]*ny+d[2]*nz,r=[d[0]-2*dn*nx,d[1]-2*dn*ny,d[2]-2*dn*nz],c=env(...r),fr=.65+.35*Math.pow(1+dn,3);
   acc=acc.map((q,k)=>q+c[k]*fr*.95);a++}
  const q=(j*w+i)*4;if(a){for(let k=0;k<3;k++)out.data[q+k]=cl(Math.pow(acc[k]/a,.85),0,1)*255;out.data[q+3]=a/2*255}}
 return out}
// animation : une image par cran de rotation, calculées au fil de l'eau
const SHAPES={hangar:hangarSDF,cube:cubeSDF};
function spinner(cv){
 const sdf=SHAPES[cv.dataset.shape||'hangar'],w=+cv.dataset.w||320,h=+cv.dataset.h||240,frames=+cv.dataset.frames||32,pitch=+cv.dataset.pitch||0,zoom=+cv.dataset.zoom||1.3,period=+cv.dataset.period||9000;
 const g=cv.getContext('2d');cv.width=w;cv.height=h;const imgs=new Array(frames);let k=0;
 function next(){if(k>=frames)return;imgs[k]=chrome(sdf,w,h,(k/frames)*Math.PI*2,pitch,zoom);if(k==0)g.putImageData(imgs[0],0,0);k++;setTimeout(next,0)}
 next();
 if(!still){const t0=performance.now();(function loop(t){const i=Math.floor(((t-t0)/period)*frames)%frames;if(imgs[i])g.putImageData(imgs[i],0,0);requestAnimationFrame(loop)})(t0)}
}
// rendu temps réel sur la carte graphique : même scène que chrome(), portée en GLSL
const GL_SHAPES={
 hangar:`float sdf(vec3 p){float yy=p.y+.45;float s=max(max(length(vec2(p.x,yy))-1.,-yy),abs(p.z)-.32);
  s=max(s,-rbox(vec3(p.x,yy-.32,p.z),vec3(.42,.34,1.),.06));
  vec3 q=vec3(p.x,yy-.68,p.z-.32);float pl=min(rbox(q,vec3(.03,.16,.05),.02),rbox(q+vec3(0.,.01,0.),vec3(.22,.025,.05),.015));
  pl=min(pl,rbox(q-vec3(0.,.13,0.),vec3(.08,.02,.05),.01));return max(s,-pl);}`,
 cube:`float sdf(vec3 p){return rbox(p,vec3(.62),.2);}`};
const GL_FRAG=body=>`precision highp float;uniform vec2 R;uniform float Y,P,Z;
float rbox(vec3 p,vec3 b,float r){vec3 q=abs(p)-b+r;return length(max(q,0.))+min(max(q.x,max(q.y,q.z)),0.)-r;}
${body}
float f(vec3 p){float cy=cos(Y),sy=sin(Y),cp=cos(P),sp=sin(P);float x1=p.x*cy+p.z*sy,z1=-p.x*sy+p.z*cy;return sdf(vec3(x1,p.y*cp-z1*sp,p.y*sp+z1*cp));}
vec3 env(vec3 d){float h=d.y;vec3 c;
 if(h>-.12){float t=pow(clamp((h+.12)/1.12,0.,1.),.6);c=vec3(.42,.44,.5)+vec3(.58,.56,.5)*t;}else{float t=pow(clamp((-h-.12)/.88,0.,1.),.5);c=vec3(.04,.07,.16)+vec3(.04,.12,.45)*t;}
 float band=exp(-pow((h+.12)/.025,2.));c*=1.-band*.85;
 float sx=exp(-(pow(d.x-.7,2.)+pow(d.y-.2,2.)+pow(d.z-.2,2.))*8.);c+=sx*vec3(1.2,.55,.15);
 float sb=exp(-(pow(d.x+.8,2.)+pow(d.y-.3,2.))*6.);c+=sb*vec3(.2,.35,1.1);return c;}
void main(){vec3 acc=vec3(0.);float a=0.;vec3 eye=vec3(0.,0.,4.2);
 for(int s=0;s<4;s++){vec2 o=vec2(s==0||s==2?.25:.75,s<2?.25:.75);vec2 px=gl_FragCoord.xy-.5+o;
  vec2 uv=vec2((px.x/R.x-.5)*2.*(R.x/R.y),(px.y/R.y-.5)*2.)/Z;vec3 d=normalize(vec3(uv,-2.6));
  float t=2.;bool hit=false;for(int n=0;n<90;n++){float hd=f(eye+d*t);if(hd<.001){hit=true;break;}t+=hd;if(t>7.)break;}
  if(!hit)continue;vec3 p=eye+d*t;vec2 e=vec2(.001,0.);
  vec3 nr=normalize(vec3(f(p+e.xyy)-f(p-e.xyy),f(p+e.yxy)-f(p-e.yxy),f(p+e.yyx)-f(p-e.yyx)));
  float dn=dot(d,nr);acc+=env(reflect(d,nr))*(.65+.35*pow(1.+dn,3.))*.95;a+=1.;}
 if(a<1.){gl_FragColor=vec4(0.);return;}float al=a/4.;gl_FragColor=vec4(pow(clamp(acc/a,0.,1.),vec3(.85))*al,al);}`;
function glSpinner(cv){
 const g=cv.getContext('webgl',{premultipliedAlpha:true,alpha:true,antialias:false});if(!g)return false;
 const body=GL_SHAPES[cv.dataset.shape||'hangar'];if(!body)return false;
 const sh=(type,src)=>{const s=g.createShader(type);g.shaderSource(s,src);g.compileShader(s);return g.getShaderParameter(s,g.COMPILE_STATUS)?s:null};
 const vs=sh(g.VERTEX_SHADER,'attribute vec2 v;void main(){gl_Position=vec4(v,0.,1.);}'),fs=sh(g.FRAGMENT_SHADER,GL_FRAG(body));if(!vs||!fs)return false;
 const pr=g.createProgram();g.attachShader(pr,vs);g.attachShader(pr,fs);g.linkProgram(pr);if(!g.getProgramParameter(pr,g.LINK_STATUS))return false;
 g.useProgram(pr);g.bindBuffer(g.ARRAY_BUFFER,g.createBuffer());g.bufferData(g.ARRAY_BUFFER,new Float32Array([-1,-1,3,-1,-1,3]),g.STATIC_DRAW);
 const loc=g.getAttribLocation(pr,'v');g.enableVertexAttribArray(loc);g.vertexAttribPointer(loc,2,g.FLOAT,false,0,0);
 const U=n=>g.getUniformLocation(pr,n),uR=U('R'),uY=U('Y');
 g.uniform1f(U('P'),+cv.dataset.pitch||0);g.uniform1f(U('Z'),+cv.dataset.zoom||1.3);
 const period=+cv.dataset.period||9000;let vis=true,run=false;
 const size=()=>{const r=cv.getBoundingClientRect(),d=min(2,devicePixelRatio||1);cv.width=max(1,Math.round(r.width*d));cv.height=max(1,Math.round(r.height*d));g.viewport(0,0,cv.width,cv.height);g.uniform2f(uR,cv.width,cv.height)};
 const draw=t=>{g.uniform1f(uY,(t/period)*Math.PI*2);g.clearColor(0,0,0,0);g.clear(g.COLOR_BUFFER_BIT);g.drawArrays(g.TRIANGLES,0,3)};
 const loop=t=>{if(!vis){run=false;return}draw(t);requestAnimationFrame(loop)};
 const start=()=>{if(!run&&!still){run=true;requestAnimationFrame(loop)}};
 size();addEventListener('resize',()=>{size();if(still)draw(0)});draw(0);
 new IntersectionObserver(([en])=>{vis=en.isIntersecting;if(vis)start()}).observe(cv);
 return true}
$$('canvas.chrome').forEach(cv=>{if(!glSpinner(cv))spinner(cv)});

/* défilant */
$$('.mq .t').forEach(t=>{const items=t.dataset.items.split('|');t.innerHTML=[...items,...items].map(s=>`<span>${s}</span>`).join('')});

/* phrases qui s'allument au défilement : on enveloppe chaque mot */
$$('.reveal').forEach(el=>{const walk=n=>{[...n.childNodes].forEach(c=>{if(c.nodeType==3){const f=document.createDocumentFragment();c.textContent.split(/(\s+)/).forEach(p=>{if(!p)return;if(/^\s+$/.test(p))f.append(p);else{const s=document.createElement('span');s.className='w';s.textContent=p;f.append(s)}});c.replaceWith(f)}else if(c.nodeType==1&&!c.classList.contains('chip')&&!c.classList.contains('pill'))walk(c)})};walk(el)});
{const ws=$$('.w');const lit=()=>{const vh=innerHeight;ws.forEach(w=>w.classList.toggle('lit',w.getBoundingClientRect().top<vh*.72))};addEventListener('scroll',lit,{passive:true});lit()}

/* pastille de boot */
$$('.ms').forEach(el=>{if(!still)setInterval(()=>{el.textContent=(24+Math.floor(Math.random()*11))+' ms'},1400)});

/* drapeau vu à travers le verre */
$$('canvas.flag').forEach(f=>{const fg=f.getContext('2d');f.width=140;f.height=86;(function fl(t){t=(t||0)/1000;fg.fillStyle='#1838C8';fg.fillRect(0,0,140,86);
 for(let i=0;i<12;i++){const a=i/12*Math.PI*2,x=70+Math.cos(a)*27,y=43+Math.sin(a)*27,r=4.2;fg.fillStyle='#FFCC00';fg.beginPath();for(let k=0;k<10;k++){const rr=k%2?r*.42:r,aa=-Math.PI/2+k*Math.PI/5;fg.lineTo(x+Math.cos(aa)*rr,y+Math.sin(aa)*rr)}fg.closePath();fg.fill()}
 const src=fg.getImageData(0,0,140,86);fg.clearRect(0,0,140,86);
 for(let x=0;x<140;x+=7){const o=sin(t*1.5+x/140*6)*2;fg.putImageData(src,o,0,x,0,7,86);const gr=fg.createLinearGradient(x,0,x+7,0);gr.addColorStop(0,'rgba(255,255,255,.28)');gr.addColorStop(1,'rgba(0,0,0,.45)');fg.fillStyle=gr;fg.fillRect(x,0,7,86)}
 if(!still)requestAnimationFrame(fl)})()});

/* journal de boot */
$$('.boot').forEach(el=>{const lines=el.dataset.lines.split('|');let i=0;const add=()=>{if(i<lines.length){el.innerHTML+=lines[i++]+'<br>';setTimeout(add,500)}};setTimeout(add,900)});

/* étapes + code */
{const steps=$$('.step'),pre=$('stepcode'),tabs=$$('.code .bar span');if(steps.length&&pre){
 let lang='mcp',cur=0;
 const CODE={ts:[
`<span class="c"># create a VM: 1 GB, ready in about 3 s</span>
curl -X POST https://api.usehangar.ai/vms \\
  -H <span class="s">"Authorization: Bearer $HANGAR_API_KEY"</span> \\
  -d <span class="s">'{"mem_mib": 1024, "internet": true}'</span>`,
`curl -X POST https://api.usehangar.ai/vms/$VM/exec \\
  -H <span class="s">"Authorization: Bearer $HANGAR_API_KEY"</span> \\
  -d <span class="s">'{"cmd": "git clone $REPO app && cd app && npm test"}'</span>`,
`<span class="c"># memory kept, billing stops</span>
curl -X POST https://api.usehangar.ai/vms/$VM/pause -H <span class="s">"Authorization: ..."</span>

<span class="c"># nothing left on disk</span>
curl -X DELETE https://api.usehangar.ai/vms/$VM -H <span class="s">"Authorization: ..."</span>`],
 mcp:[
`<span class="c">// claude_desktop_config.json, or any MCP client</span>
{ <span class="s">"mcpServers"</span>: { <span class="s">"hangar"</span>: {
    <span class="s">"command"</span>: <span class="s">"npx"</span>, <span class="s">"args"</span>: [<span class="s">"-y"</span>, <span class="s">"@gethangar/mcp"</span>],
    <span class="s">"env"</span>: { <span class="s">"HANGAR_API_KEY"</span>: <span class="s">"mvm_..."</span> } } } }`,
`<span class="c">Your agent now has these tools:</span>
create_vm   run_command   write_file
list_vms    destroy_vm`,
`<span class="c">Idle VMs hibernate by themselves.
You only pay for the seconds they ran.</span>`]};
 const show=()=>{pre.innerHTML=CODE[lang][cur];steps.forEach((s,i)=>s.classList.toggle('cur',i==cur));tabs.forEach(t=>t.classList.toggle('cur',t.dataset.l==lang))};
 steps.forEach((s,i)=>s.onclick=()=>{cur=i;show()});tabs.forEach(t=>t.onclick=()=>{lang=t.dataset.l;show()});show();
 if(!still)setInterval(()=>{if(!document.hidden){cur=(cur+1)%3;show()}},6000)}}

/* console vivante */
{const tb=$('vms');if(tb){const names=['research-agent','codegen-pr','sql-runner','scraper','eval-batch','pdf-parser','browser-task','test-suite'];
 let rows=[['research-agent-114','run','2 GB','eu-1','2h 14m'],['codegen-pr-481','run','1 GB','eu-1','4m 12s'],['eval-batch-12','idle','2 GB','eu-2','paused'],['scraper-207','run','1 GB','eu-2','38s'],['pdf-parser-560','run','1 GB','eu-1','12m'],['notebook-3','idle','4 GB','eu-1','paused']];
 if(FR)rows.forEach(r=>{r[2]=r[2].replace('GB','Go');if(r[4]=='paused')r[4]='en pause'});
 const L=FR?{run:'active',bt:'démarre',idle:'en pause'}:{run:'running',bt:'booting',idle:'paused'};
 const draw=()=>{tb.innerHTML=rows.map(r=>`<tr><td class="mono">${r[0]}</td><td><span class="st8 ${r[1]}"><i></i>${L[r[1]]}</span></td><td>${r[2]}</td><td class="mono">${r[3]}</td><td>${r[4]}</td></tr>`).join('');const c=$('vmcount');if(c)c.textContent=rows.filter(r=>r[1]=='run').length+(FR?' actives':' running')};
 draw();if(!still)setInterval(()=>{const n=names[Math.floor(Math.random()*names.length)]+'-'+Math.floor(100+Math.random()*900),ms=(1.1+Math.random()*.4).toFixed(1);rows.unshift([n,'bt',FR?'1 Go':'1 GB',Math.random()<.6?'eu-1':'eu-2','0s']);rows=rows.slice(0,6);draw();setTimeout(()=>{rows[0][1]='run';rows[0][4]=FR?ms.replace('.',',')+' s de boot':ms+' s boot';draw()},800)},3500)}}

/* calculateur par charge : Hangar et, une fois les prix sourcés, les autres fournisseurs */
{const ses=$('k-ses');if(ses){
 const SES=[100,250,500,1000,2500,5000,10000,25000,50000,100000];
 // prix publics relevés sur les pages officielles (voir les sources sous le graphique) ; vide = pas de comparaison
 const COMP=window.HANGAR_COMPARE||{rate:1,date:'',list:[]};
 const st={len:.5,peak:5,size:1,busy:.25};
 const fmt=v=>{const t=v.toLocaleString(LOC,{minimumFractionDigits:v<100?2:0,maximumFractionDigits:v<100?2:0});return FR?t+'\u00a0€':'€'+t};
 const num=v=>v.toLocaleString(LOC,{maximumFractionDigits:1});
 $$('.calc2 .chips').forEach(c=>c.querySelectorAll('button').forEach(b=>b.onclick=()=>{c.querySelectorAll('button').forEach(x=>x.classList.toggle('on',x==b));st[c.dataset.k]=+b.dataset.v;f()}));
 const f=()=>{const n=SES[+ses.value],h=n*st.len,units=h*st.size,vcpu=st.size/2,gb=st.size;
  $('k-ses-v').textContent=num(n);
  const use=h*gb*0.015,packs=Math.max(0,Math.ceil((st.peak-5)/5));
  const free=h<=20&&st.peak<=1&&st.len<=1&&st.size==1;
  const cost=free?0:Math.max(19,use)+packs*25;
  const lenTxt=st.len<1?Math.round(st.len*60)+' min':st.len+' h',GB=FR?'Go':'GB';
  $('k-out').firstChild.textContent=fmt(cost);
  $('k-formula').textContent=FR?`${num(n)} × ${lenTxt} = ${num(h)} h × ${gb} Go × 0,015 € = ${fmt(use)} d'usage`:`${num(n)} × ${lenTxt} = ${num(h)} h × ${gb} GB × €0.015 = ${fmt(use)} of usage`;
  let plan=FR?(free?'Offre Free : 20 heures de VM par mois, 1 VM à la fois, sessions d\'1 h.':
   `Pro : 19 € de crédit d'usage${use>19?`, puis ${fmt(use-19)} au-delà`:', qui couvre cette charge'}${packs?`, plus ${packs} pack${packs>1?'s':''} de 5 VM en même temps (${fmt(packs*25)})`:''}.`):(free?'Free plan: 20 VM hours a month, 1 VM at a time, 1 h sessions.':
   `Pro: €19 of usage credit${use>19?`, then ${fmt(use-19)} beyond it`:', which covers this workload'}${packs?`, plus ${packs} pack${packs>1?'s':''} of 5 VMs at once (${fmt(packs*25)})`:''}.`);
  if(st.peak>20)plan+=FR?' Les packs dépendent de la place disponible : parlez-nous-en d\'abord.':' Packs depend on free capacity, talk to us first.';
  $('k-plan').textContent=plan;
  const bars=$('k-bars'),src=$('k-src');
  if(!COMP.show||!COMP.list.length){bars.innerHTML='';src.textContent='';return}
  const rows=[{name:'Hangar',v:cost,me:1}].concat(COMP.list.map(c=>{
   return {name:c.name,v:c.cost(h,n,vcpu,gb,st.busy,st.peak)/COMP.rate}})).sort((a,b)=>a.v-b.v);
  const top=Math.max(...rows.map(r=>r.v),1),me=Math.max(cost,.01);
  bars.innerHTML=rows.map(r=>`<span class="${r.me?'me':''}">${r.name}</span><div class="bar ${r.me?'me':''}" style="width:${Math.max(1,r.v/top*100)}%"></div><span class="${r.me?'me':''}">${fmt(r.v)}</span><span class="x">${r.me?'':(r.v/me>=1.05?(FR?(r.v/me).toFixed(1).replace('.',',')+'×':(r.v/me).toFixed(1)+'x'):'')}</span>`).join('');
  src.innerHTML=FR?`Même charge, calculée avec les tarifs publics de chaque fournisseur sur l'offre la moins chère qui convient, hors crédits d'essai ponctuels et disque, relevés le ${COMP.dateFr||COMP.date}. Les tailles sont arrondies à la plus petite VM proposée par chaque fournisseur. Dollars convertis au taux BCE de ${String(COMP.rate).replace('.',',')}. Sources : `+COMP.list.map(c=>`<a href="${c.url}" rel="nofollow noopener" target="_blank">${c.name}</a>`).join(', ')+'.':`Same workload priced from each provider's public rates on the cheapest plan that fits, excluding one-time trial credits and disk, checked ${COMP.date}. Sizes are rounded up to each provider's smallest allowed VM. USD converted at the ECB rate of ${COMP.rate}. Sources: `+COMP.list.map(c=>`<a href="${c.url}" rel="nofollow noopener" target="_blank">${c.name}</a>`).join(', ')+'.'};
 ses.oninput=f;f()}}

/* docs : onglets et copier */
$$('.blk').forEach(b=>{const tabs=[...b.querySelectorAll('.bar span')],pres=[...b.querySelectorAll('pre')];
 const show=i=>{tabs.forEach((t,j)=>t.classList.toggle('cur',i==j));pres.forEach((p,j)=>p.style.display=i==j?'':'none')};
 tabs.forEach((t,i)=>t.onclick=()=>show(i));if(tabs.length)show(0);
 const btn=b.querySelector('button');if(btn)btn.onclick=()=>{const p=pres.find(p=>p.style.display!='none')||pres[0];navigator.clipboard?.writeText(p.innerText).catch(()=>{});window.hgTrack?.('code_copied',{source:'docs_block',path:location.pathname});btn.textContent=FR?'Copié':'Copied';setTimeout(()=>btn.textContent=FR?'Copier':'Copy',1400)}});

$$('.cp').forEach(b=>b.onclick=()=>{navigator.clipboard?.writeText(b.dataset.c).catch(()=>{});window.hgTrack?.('code_copied',{source:'copy_button',path:location.pathname});const s=b.lastChild.textContent;b.lastChild.textContent=FR?'Copié':'Copied';setTimeout(()=>b.lastChild.textContent=s,1300)});
/* cas d'usage : bouton copier sur chaque prompt */
$$('.use').forEach(u=>{const tag=u.querySelector('.tag'),f=document.createElement('div'),b=document.createElement('button'),L=FR?'Copier':'Copy';
 f.className='ufoot';b.type='button';b.className='copy';b.textContent=L;u.append(f);f.append(tag,b);
 b.onclick=()=>{navigator.clipboard?.writeText(u.querySelector('p').innerText).catch(()=>{});window.hgTrack?.('prompt_copied',{prompt:u.querySelector('b').textContent});b.textContent=FR?'Copié':'Copied';setTimeout(()=>b.textContent=L,1300)}});
requestAnimationFrame(()=>$$('.hero').forEach(h=>h.classList.add('on')));
})();

/* liste d'attente : formulaire en modale, ouvert par tout élément [data-wl] */
(()=>{const FR=document.documentElement.lang=='fr';
 const T=FR?{plans:[['free','Free','0 € · 20 h'],['pro','Pro','19 € / mois'],['sovereign','Sovereign','dédié']],close:'Fermer',tag:'bêta privée · eu-1',h:'Un <em>hangar</em> pour vos agents.',p:"Nous ouvrons les places par vagues. Laissez votre e-mail : votre clé d'API arrivera dans votre boîte.",email:'E-mail professionnel',ph:'vous@entreprise.fr',join:"Rejoindre la liste",plan:'Offre',more:'En dire plus (facultatif)',co:'Entreprise',uc:'Que vont exécuter vos agents ? Génération de code, scraping, tests...',ucl:'Que vont exécuter vos agents ?',f1:'Serveurs UE · droit européen',f2:'jamais de spam',back:'Retour au site',bad:'Saisissez un e-mail valide.',sending:'Envoi...',err:'Une erreur est survenue',retry:'. Réessayez.',okh:"Vous êtes <em>sur la liste.</em>",oks:'Décollage bientôt.',done:e=>'Nous écrirons à '+e+" dès que votre place s'ouvre, avec votre clé d'API et un guide de démarrage."}
 :{plans:[['free','Free','€0 · 20 h'],['pro','Pro','€19 / month'],['sovereign','Sovereign','dedicated']],close:'Close',tag:'private beta · eu-1',h:'Get a <em>hangar</em> for your agents.',p:'We open slots in waves. Leave your email and your API key will land in your inbox.',email:'Work email',ph:'you@company.eu',join:'Join the waitlist',plan:'Plan',more:'Tell us more (optional)',co:'Company',uc:'What will your agents run? Code generation, scraping, tests...',ucl:'What will your agents run?',f1:'EU servers · EU law',f2:'no spam, ever',back:'Back to the site',bad:'Please enter a valid email.',sending:'Sending...',err:'Something went wrong',retry:'. Please try again.',okh:"You're <em>on the list.</em>",oks:'Cleared for take-off soon.',done:e=>'We will write to '+e+' when your slot opens, with your API key and a quickstart.'};
 const PLANS=T.plans;
 const API=window.HANGAR_API||'https://api.usehangar.ai';
 // Inscription directe : seulement si l'API dit qu'elle est ouverte ; sinon la liste d'attente reste telle quelle.
 const S=FR?{tag:'bêta ouverte · eu-1',h:"Votre clé d'API, <em>tout de suite.</em>",p:"Laissez votre e-mail : vous recevez un lien, vous cliquez, votre clé s'affiche. Offre gratuite, sans carte bancaire.",join:'Recevoir mon lien',okh:'Regardez <em>votre boîte mail.</em>',oks:'Le lien est valable une heure.',done:e=>'Nous venons d\'écrire à '+e+". Ouvrez le lien pour créer votre clé d'API. Rien reçu ? Regardez les indésirables.",full:'Plus de place pour le moment : nous vous avons inscrit sur la liste d\'attente.',cta:{'Demander un accès anticipé':"Obtenir une clé d'API",'Accès anticipé':'Obtenir une clé','Commencer gratuitement':'Obtenir une clé'}}
  :{tag:'open beta · eu-1',h:'Your API key, <em>right now.</em>',p:'Leave your email: you get a link, you click, your key appears. Free plan, no card.',join:'Send my link',okh:'Check <em>your inbox.</em>',oks:'The link is valid for one hour.',done:e=>'We just wrote to '+e+'. Open the link to create your API key. Nothing there? Check your spam folder.',full:'No room right now: we added you to the waitlist.',cta:{'Request early access':'Get an API key','Early access':'Get a key','Start free':'Get a key'}};
 let direct=false;
 const d=document.createElement('dialog');d.className='wl';d.id='early-access';d.setAttribute('aria-labelledby','wl-t');
 d.innerHTML=`<button class="x" type="button" aria-label="${T.close}">×</button>
<div class="top"><span class="tag"><i></i>${T.tag}</span>
<h2 id="wl-t">${T.h}</h2>
<p>${T.p}</p></div>
<form novalidate>
<div><div class="lab">${T.email}</div><div class="em"><input name="email" type="email" required autocomplete="email" placeholder="${T.ph}" aria-label="${T.email}"><button class="b1" type="submit">${T.join}</button></div></div>
<div><div class="lab">${T.plan}</div><div class="seg" role="radiogroup">${PLANS.map(([k,n,s],i)=>`<label><input type="radio" name="plan" value="${k}"${i?'':' checked'}><span>${n}<small>${s}</small></span></label>`).join('')}</div></div>
<details><summary>${T.more}</summary><div class="more"><input name="company" autocomplete="organization" placeholder="${T.co}" aria-label="${T.co}"><textarea name="usecase" maxlength="1000" placeholder="${T.uc}" aria-label="${T.ucl}"></textarea></div></details>
<input class="hp" name="website" tabindex="-1" autocomplete="off" aria-hidden="true">
<div class="msg" role="status"></div>
<div class="foot2"><span>${T.f1}</span><span>${T.f2}</span></div>
</form>
<div class="done"><p></p><button class="b2" type="button">${T.back}</button></div>`;
 document.body.append(d);
 const f=d.querySelector('form'),msg=d.querySelector('.msg'),btn=f.querySelector('[type=submit]'),h=d.querySelector('h2'),sub=d.querySelector('.top p');
 const H0=h.innerHTML,S0=sub.textContent;
 const tag=d.querySelector('.tag'),TAG0=tag.innerHTML;
 const mode=()=>{const free=direct&&f.plan.value=='free';if(d.classList.contains('ok'))return;h.innerHTML=free?S.h:H0;sub.textContent=free?S.p:S0;btn.textContent=free?S.join:T.join;tag.innerHTML=direct?'<i></i>'+S.tag:TAG0};
 f.addEventListener('change',e=>{if(e.target.name=='plan')mode()});
 fetch(API+'/signup').then(r=>r.json()).then(j=>{if(!j.open)return;direct=true;mode();
  document.querySelectorAll('[data-wl]').forEach(a=>{if(a.dataset.plan&&a.dataset.plan!='free')return;const n=a.lastChild;if(n&&n.nodeType==3&&S.cta[n.textContent.trim()])n.textContent=S.cta[n.textContent.trim()]})}).catch(()=>{});
 const open=plan=>{f.reset();d.classList.remove('ok');h.innerHTML=H0;sub.textContent=S0;msg.textContent='';msg.className='msg';
  const r=f.querySelector(`input[name=plan][value="${plan}"]`);if(r)r.checked=true;mode();window.hgTrack?.('signup_modal_opened',{plan:f.plan.value,direct_signup:direct,path:location.pathname});d.showModal?d.showModal():d.setAttribute('open','');f.email.focus()};
 document.addEventListener('click',e=>{const a=e.target.closest('[data-wl]');if(!a)return;e.preventDefault();open(a.dataset.plan)});
 d.querySelector('.x').onclick=d.querySelector('.done .b2').onclick=()=>d.close();
 d.addEventListener('click',e=>{if(e.target===d)d.close()});
 if(location.hash==='#early-access')open(new URLSearchParams(location.search).get('plan'));
 f.onsubmit=async e=>{e.preventDefault();
  if(!f.email.checkValidity()){msg.className='msg err';msg.textContent=T.bad;f.email.focus();return}
  btn.disabled=true;msg.className='msg';msg.textContent=T.sending;
  try{const data={...Object.fromEntries(new FormData(f)),lang:FR?'fr':'en',source:location.pathname.slice(0,40)};
   const post=path=>fetch(API+path,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(data)});
   let sent=false,full=false;
   if(direct&&data.plan=='free'){const r=await post('/signup');if(r.ok)sent=true;else if(r.status==503)full=true;else throw new Error(T.err)}
   if(!sent){const r=await post('/waitlist');if(!r.ok)throw new Error(T.err)}
   h.innerHTML=sent?S.okh:T.okh;sub.textContent=sent?S.oks:T.oks;
   d.querySelector('.done p').textContent=sent?S.done(f.email.value):(full?S.full+' ':'')+T.done(f.email.value);
   d.classList.add('ok');btn.disabled=false;window.hgTrack?.('signup_submitted',{plan:data.plan,result:sent?'key_email_sent':full?'waitlist_full':'waitlist'});window.hgLog?.('info','signup request completed',{plan:data.plan,result:sent?'key_email_sent':full?'waitlist_full':'waitlist'})}
  catch(err){window.hgLog?.('error','signup request failed',{path:location.pathname});msg.className='msg err';msg.textContent=err.message+T.retry;btn.disabled=false}}})();

/* ---------- icônes en pointillisme 3D (publics) ---------- */
(()=>{
const still=matchMedia('(prefers-reduced-motion: reduce)').matches,PI=Math.PI;
// surfaces échantillonnées en grille régulière : l'effet pointilliste vient de la trame
const box=(P,x0,x1,y0,y1,z0,z1,s)=>{const n=(a,b)=>Math.max(1,Math.round((b-a)/s)),nx=n(x0,x1),ny=n(y0,y1),nz=n(z0,z1);
 for(let i=0;i<=nx;i++)for(let j=0;j<=ny;j++){const x=x0+(x1-x0)*i/nx,y=y0+(y1-y0)*j/ny;P.push([x,y,z0],[x,y,z1])}
 for(let k=1;k<nz;k++)for(let j=0;j<=ny;j++){const z=z0+(z1-z0)*k/nz,y=y0+(y1-y0)*j/ny;P.push([x0,y,z],[x1,y,z])}
 for(let i=1;i<nx;i++)for(let k=1;k<nz;k++){const x=x0+(x1-x0)*i/nx,z=z0+(z1-z0)*k/nz;P.push([x,y0,z],[x,y1,z])}};
const lathe=(P,cx,cz,r0,r1,y0,y1,s)=>{const ny=Math.max(1,Math.round((y1-y0)/s));
 for(let j=0;j<=ny;j++){const t=j/ny,r=r0+(r1-r0)*t,y=y0+(y1-y0)*t,m=Math.max(1,Math.round(2*PI*r/s));
  for(let i=0;i<m;i++){const a=2*PI*i/m+j*.5;P.push([cx+r*Math.cos(a),y,cz+r*Math.sin(a)])}}};
const SHAPES={
 rocket(){const P=[],s=.075;lathe(P,0,0,.27,.27,-.5,.3,s);lathe(P,0,0,.27,.02,.3,.92,s);lathe(P,0,0,.17,.22,-.66,-.5,s);
  for(let f=0;f<3;f++){const a=f*2*PI/3+PI/6,c=Math.cos(a),sn=Math.sin(a);
   for(let u=0;u<=5;u++)for(let v=0;v<=5-u;v++){const r=.27+u*.075,y=-.62+v*.075+u*.02;P.push([r*c,y,r*sn])}}
  for(let k=0;k<4;k++)lathe(P,0,0,.09-k*.02,.09-k*.02,-.75-k*.06,-.75-k*.06,.06);return P},
 tower(){const P=[],s=.09;box(P,-.42,.08,-.9,.72,-.25,.25,s);box(P,.12,.55,-.9,.12,-.2,.2,s);
  for(let y=.72;y<=.95;y+=.06)P.push([-.17,y,0]);return P},
 columns(){const P=[],s=.08;box(P,-.85,.85,-.92,-.78,-.42,.42,s);box(P,-.75,.75,-.78,-.68,-.34,.34,s);
  for(const x of[-.56,-.19,.19,.56])for(const z of[-.2,.2])lathe(P,x,z,.075,.065,-.68,.34,s);
  box(P,-.78,.78,.34,.48,-.3,.3,s);
  for(let j=0;j<=5;j++){const y=.48+j*.07,w=.78*(1-j/5.4);for(let x=-w;x<=w+1e-6;x+=s)P.push([x,y,-.3],[x,y,.3]);for(let z=-.3;z<=.3;z+=s)P.push([-w,y,z],[w,y,z])}
  return P},
 // globe barré : pas de réseau (la barre est posée face à la vue fixe)
 offline(){const P=[],R=.7,n=9;for(let j=-n;j<=n;j++){const f=j*PI/(2*n+1.2),y=R*Math.sin(f),r=R*Math.cos(f),m=Math.max(4,Math.round(2*PI*r/.1));
   for(let i=0;i<m;i++){const a=2*PI*i/m+j*.4;P.push([r*Math.cos(a),y,r*Math.sin(a)])}}
  const N=[-.54,.371,-.756],D=[.423,-.657,-.624],O=[.728,.657,-.197];
  for(let t=-1;t<=1.001;t+=.04)for(const w of[-.05,.05])P.push([0,1,2].map(i=>N[i]*.82+D[i]*t+O[i]*w));return P},
 // un cube dense dans une cage : le noyau propre à la VM
 kernel(){const P=[];box(P,-.3,.3,-.3,.3,-.3,.3,.06);
  const e=.7,st=.1167;for(let t=-e;t<=e+1e-6;t+=st)for(const u of[-e,e])for(const v of[-e,e])P.push([t,u,v],[u,t,v],[u,v,t]);return P},
 // un cube qui se défait en poussière : détruit, illisible
 shred(){const Q=[],P=[];box(Q,-.5,.5,-.86,.14,-.5,.5,.083);let k=7;const rnd=()=>{k=(k*16807)%2147483647;return k/2147483647};
  for(const[x,y,z]of Q){const h=Math.max(0,(y+.5)/.64),d=h*h;if(d>0&&rnd()<d*.55)continue;
   P.push([x+(rnd()-.5)*d*.9+d*.28,y+d*(.25+rnd()*.75),z+(rnd()-.5)*d*.9])}
  return P}};
document.querySelectorAll('canvas.dots').forEach((cv,idx)=>{
 const P=(SHAPES[cv.dataset.shape]||SHAPES.rocket)(),g=cv.getContext('2d');let W,H;const d=Math.min(2,devicePixelRatio||1);
 const size=()=>{const r=cv.getBoundingClientRect();W=cv.width=Math.max(1,Math.round(r.width*d));H=cv.height=Math.max(1,Math.round(r.height*d))};
 const tilt=-.38,ct=Math.cos(tilt),st=Math.sin(tilt),buf=new Float32Array(P.length*3);
 const draw=()=>{const a=-.62,ca=Math.cos(a),sa=Math.sin(a),S=Math.min(W,H)*.34;g.clearRect(0,0,W,H);
  for(let i=0;i<P.length;i++){const[x,y,z]=P[i],x1=x*ca+z*sa,z1=-x*sa+z*ca,y2=y*ct-z1*st,z2=y*st+z1*ct,f=3.2/(3.2+z2);
   buf[i*3]=W/2+x1*S*f;buf[i*3+1]=H/2-y2*S*f;buf[i*3+2]=z2}
  const o=[...P.keys()].sort((i,j)=>buf[j*3+2]-buf[i*3+2]);
  for(const i of o){const z=buf[i*3+2],k=(1-z)/2;g.globalAlpha=.18+.82*k*k;g.fillStyle='#fff';g.beginPath();g.arc(buf[i*3],buf[i*3+1],(.6+.9*k)*d,0,2*PI);g.fill()}};
 // vue fixe de trois quarts, sans rotation
 size();draw();addEventListener('resize',()=>{size();draw()});
});
})();

/* ---------- page de statut : vérifications en direct ---------- */
(()=>{const T=document.getElementById('status');if(!T)return;const FR=document.documentElement.lang=='fr';
 T.querySelectorAll('tr[data-check]').forEach(async tr=>{const s=tr.querySelector('.s'),t=tr.querySelector('.t'),t0=performance.now();
  try{const r=await fetch(tr.dataset.check,{method:tr.dataset.check=='/'?'HEAD':'GET',cache:'no-store'});const ms=Math.round(performance.now()-t0);
   const ok=String(r.status)==tr.dataset.ok;s.innerHTML=`<span class="dot ${ok?'up':'down'}"></span>${ok?(FR?'Opérationnel':'Operational'):(FR?'Ne répond pas':'Not responding')}`;t.textContent=ok?(FR?`Réponse en ${ms} ms depuis votre navigateur.`:`Answered in ${ms} ms from your browser.`):(FR?`Réponse inattendue (HTTP ${r.status}).`:`Unexpected answer (HTTP ${r.status}).`)}
  catch(e){s.innerHTML='<span class="dot down"></span>'+(FR?'Ne répond pas':'Not responding');t.textContent=FR?'Aucune réponse depuis votre navigateur.':'No answer from your browser.'}});
 document.getElementById('status-at').textContent=(FR?'Vérifié à ':'Checked at ')+new Date().toLocaleTimeString(FR?'fr-FR':[], {hour:'2-digit',minute:'2-digit',second:'2-digit'})+(FR?', heure locale.':', your local time.');})();

/* ---------- allumette en points blancs : on la craque, l'agent est en ligne ---------- */
(()=>{
const still=matchMedia('(prefers-reduced-motion: reduce)').matches,PI=Math.PI,R=Math.random,cos=Math.cos,sin=Math.sin,exp=Math.exp;
document.querySelectorAll('canvas.match').forEach(cv=>{
 const g=cv.getContext('2d'),d=Math.min(2,devicePixelRatio||1);let W,H,S,cx,cy,t0=0,raf=0,vis=false,prev=null;
 const size=()=>{const r=cv.getBoundingClientRect();W=cv.width=Math.max(1,Math.round(r.width*d));H=cv.height=Math.max(1,Math.round(r.height*d));S=Math.min(W,H)*.4;cx=W*.5;cy=H*.54};
 // scène 3D : boîte d'allumettes posée à plat, grattoir sur la face avant
 const BOX=[],STRIP=[],STICK=[],HEAD=[],CORE=[],OUT=[],HALO=[];
 const X0=-.85,X1=.55,Y0=-.95,Y1=-.66,Z0=-.42,Z1=.42,st=.055;
 for(let x=X0;x<=X1+1e-6;x+=st)for(let z=Z0;z<=Z1+1e-6;z+=st)BOX.push([x,Y1,z]);
 for(let x=X0;x<=X1+1e-6;x+=st)for(let y=Y0;y<=Y1+1e-6;y+=st)BOX.push([x,y,Z0]);
 for(let z=Z0;z<=Z1+1e-6;z+=st)for(let y=Y0;y<=Y1+1e-6;y+=st)BOX.push([X1,y,z],[X0,y,z]);
 for(let x=X0;x<=X1+1e-6;x+=st)BOX.push([x,Y0,Z1],[x,Y1,Z1]);
 for(let i=0;i<520;i++)STRIP.push([X0+.08+R()*(X1-X0-.16),Y0+.05+R()*(Y1-Y0-.1),Z1]);
 // allumette, repère local : tête en 0, bâton vers -x
 for(let s=.07;s<=1.15;s+=.024)for(const y of[-.022,0,.022])for(const z of[-.022,0,.022])STICK.push([-s,y,z]);
 for(let i=0;i<260;i++){const u=R()*2-1,a=R()*2*PI,r=Math.sqrt(1-u*u)*Math.cbrt(R()),q=Math.cbrt(R());HEAD.push([.075*u*q,.055*r*cos(a),.055*r*sin(a)])}
 // flamme en goutte : ventre bas, pointe effilée ; v = hauteur 0..1
 const drop=(n,arr)=>{for(let i=0;i<n;i++){const v=Math.pow(R(),.9),w=Math.sqrt(v)*Math.pow(1-v,1.25)/.36;arr.push({x:(R()*2-1)*w,y:v,ph:R()*6.28,f:2+R()*5})}};
 drop(260,CORE);drop(620,OUT);
 for(let i=0;i<320;i++){const r=Math.sqrt(R()),a=R()*2*PI;HALO.push({r,a,ph:R()*6.28})}
 let sparks=[],embers=[],burst=[],smoke=[],fired=false;
 const cl=x=>Math.min(1,Math.max(0,x)),ease=x=>1-Math.pow(1-cl(x),3),io=x=>{x=cl(x);return x<.5?4*x*x*x:1-Math.pow(-2*x+2,3)/2},mix=(a,b,k)=>a+(b-a)*k;
 const yaw=-.55,pit=-.32,cy0=cos(yaw),sy0=sin(yaw),cp=cos(pit),sp=sin(pit);
 const proj=([x,y,z])=>{const x1=x*cy0+z*sy0,z1=-x*sy0+z*cy0,y2=y*cp-z1*sp,z2=y*sp+z1*cp,f=3.4/(3.4+z2);return[cx+x1*S*f,cy-y2*S*f,z2]};
 const dot=(x,y,r,a)=>{if(a<=0)return;g.globalAlpha=Math.min(1,a);g.beginPath();g.arc(x,y,r*d,0,2*PI);g.fill()};
 // chronologie : approche, appui, recul, coup sec, allumage, relevé avec rebond
 const T_IN=.45,T_PRESS=.62,T_END=.88,T_FIRE=.8,XA=X0+.16,XB=X1-.08;
 const pose=(t,now)=>{let hx,hy,hz,tilt,turn;
  if(t<T_IN){const k=ease(t/T_IN);hx=mix(X0-.2,XA,k);hy=mix(-.2,-.8,k);hz=mix(Z1+.4,Z1+.07,k);tilt=mix(.55,.14,k);turn=mix(.35,.18,k)}
  else if(t<T_PRESS){const k=io((t-T_IN)/(T_PRESS-T_IN));hx=mix(XA,XA-.07,k);hy=-.8-.012*k;hz=Z1+.07;tilt=.14-.03*k;turn=.18}
  else if(t<T_END){const u=cl((t-T_PRESS)/(T_END-T_PRESS)),k=u*u*(3-2*u)*u+ (1-u)*0;hx=mix(XA-.07,XB,Math.pow(u,1.6));hy=-.812;hz=Z1+.07;tilt=.11+.05*u;turn=.18}
  else{const u=t-T_END,k=1-exp(-4.2*u)*cos(6.5*u);hx=mix(XB,.42,k);hy=mix(-.812,.38,k);hz=mix(Z1+.07,.6,k);tilt=mix(.16,.6,k);turn=mix(.18,.34,k);
   if(u>1.2){hy+=.014*sin(now/900);tilt+=.012*sin(now/1300)}}
  const ct=cos(tilt),stt=sin(tilt),cu=cos(turn),su=sin(turn);
  const M=p=>{let[x,y,z]=p;const x1=x*ct-y*stt,y1=x*stt+y*ct;const x2=x1*cu+z*su,z2=-x1*su+z*cu;return[hx+x2,hy+y1,hz+z2]};M.hx=hx;return M};
 const frame=now=>{const t=still?9:Math.max(0,(now-t0)/1000);g.clearRect(0,0,W,H);g.fillStyle='#fff';
  const M=pose(t,now),hp=proj(M([0,0,0]));
  const vx=prev?(hp[0]-prev[0])*60:0,vy=prev?(hp[1]-prev[1])*60:0;prev=hp;
  const lit=t>=T_FIRE,gr=still?1:ease((t-T_FIRE)/.22),flare=still?1:1+.9*exp(-(t-T_FIRE)*4.5),fl=1+.07*sin(now/80)+.04*sin(now/37);
  // halo : points clairsemés qui s'éclairent autour de la flamme, plus fort à l'allumage
  if(gr>0)HALO.forEach(p=>{const rr=p.r*S*1.1*(.8+.2*flare),x=hp[0]+rr*cos(p.a),y=hp[1]-S*.22+rr*sin(p.a)*.85;dot(x,y,.8,.3*gr*flare*(1-p.r)*(1-p.r)*(.8+.2*sin(now/200+p.ph)))});
  // boîte, éclairée par la flamme
  const light=.3+.12*gr*flare;
  BOX.forEach(p=>{const q=proj(p);dot(q[0],q[1],.9,light*(1-q[2]*.4))});
  // grattoir : la trace du frottement reste chaude un instant
  const striking=t>=T_PRESS&&t<T_END,cool=cl(1-(t-T_END)/1.4);
  STRIP.forEach(p=>{const q=proj(p);let a=.5,r=1;
   if(t>=T_PRESS&&p[0]<M.hx+.02&&p[0]>XA-.1&&t<T_END+1.4){const near=striking?exp(-Math.abs(p[0]-M.hx)*14):0;a=Math.min(1,.5+.3*(striking?.6:cool)+near);r=1+.5*(striking?near:0)+.2*cool*(striking?0:1)}
   dot(q[0],q[1],r,a)});
  // allumette
  STICK.forEach(p=>{const q=proj(M(p));dot(q[0],q[1],1.15,.95-q[2]*.2)});
  HEAD.forEach(p=>{const q=proj(M(p));dot(q[0],q[1],1.25,lit?.5:.95)});
  if(!still){
   // étincelles : d'autant plus nombreuses que la tête va vite
   if(striking){const n=Math.min(9,Math.abs(vx)/(S*.35));for(let i=0;i<n;i++)sparks.push({x:hp[0],y:hp[1],vx:-vx*(.2+R()*.6)+(R()-.5)*S*.5,vy:-(.2+R()*1.3)*S,l:0,m:.2+R()*.4})}
   // allumage : éclat radial et bouffée de fumée
   if(lit&&!fired){fired=true;for(let i=0;i<90;i++){const a=R()*2*PI,v=(.6+R()*1.6)*S;burst.push({x:hp[0],y:hp[1],vx:cos(a)*v+vx*.3,vy:sin(a)*v*.8-S*.4,l:0,m:.25+R()*.3})}
    for(let i=0;i<46;i++)smoke.push({x:hp[0]+(R()-.5)*S*.1,y:hp[1]-S*.1,vx:(R()-.5)*S*.25-vx*.05,vy:-(.35+R()*.5)*S,l:0,m:1+R()*.9,ph:R()*6.28})}
   sparks=sparks.filter(p=>(p.l+=1/60)<p.m);sparks.forEach(p=>{p.x+=p.vx/60;p.y+=p.vy/60;p.vy+=S*3.4/60;dot(p.x,p.y,.9,1-p.l/p.m)});
   burst=burst.filter(p=>(p.l+=1/60)<p.m);burst.forEach(p=>{p.x+=p.vx/60;p.y+=p.vy/60;p.vx*=.93;p.vy*=.93;dot(p.x,p.y,1.1,1-p.l/p.m)});
   smoke=smoke.filter(p=>(p.l+=1/60)<p.m);smoke.forEach(p=>{p.x+=(p.vx+sin(now/260+p.ph)*S*.12)/60;p.y+=p.vy/60;p.vy*=.985;dot(p.x,p.y,.8+p.l,.3*(1-p.l/p.m))})}
  // flamme : enveloppe claire puis cœur dense ; elle traîne derrière le mouvement de la main
  if(gr>0){const fh=S*.6*gr*fl*(.75+.25*flare),fw=S*.2*gr*(.7+.3*flare),bx=hp[0],by=hp[1]-S*.02;
   const lx=Math.max(-1,Math.min(1,-vx/(S*3)))*S*.2,ly=Math.max(0,Math.min(1,vy/(S*2.2)))*.35;
   const sway=(p,k)=>sin(now/1000*p.f+p.ph)*p.y*p.y*S*.03*k+sin(now/650)*p.y*p.y*S*.04+lx*p.y*p.y;
   OUT.forEach(p=>dot(bx+p.x*fw+sway(p,1.4),by-p.y*fh*(1-ly),1,(.8-.45*p.y)));
   CORE.forEach(p=>dot(bx+p.x*fw*.45+sway(p,.6),by-p.y*fh*.5*(1-ly),1.4,1));
   if(!still&&t>T_END+.8&&R()<.1)embers.push({x:bx+(R()-.5)*fw*.4,y:by-fh*.85,vx:(R()-.5)*S*.2,vy:-S*(.2+R()*.3),l:0,ph:R()*6.28});
   embers=embers.filter(p=>(p.l+=1/60)<1);embers.forEach(p=>{p.y+=p.vy/60;p.x+=(p.vx+sin(now/240+p.ph)*S*.15)/60;dot(p.x,p.y,.7,.55*(1-p.l))})}
  if(!still&&vis)raf=requestAnimationFrame(frame)};
 const play=()=>{cancelAnimationFrame(raf);t0=performance.now()+300;sparks=[];embers=[];burst=[];smoke=[];fired=false;prev=null;raf=requestAnimationFrame(frame)};
 size();addEventListener('resize',()=>{size();if(still)frame(0)});
 if(still){frame(0);return}
 cv.style.cursor='pointer';cv.addEventListener('click',play);
 new IntersectionObserver(([e])=>{const was=vis;vis=e.isIntersecting;cancelAnimationFrame(raf);if(vis){if(!was)play();else raf=requestAnimationFrame(frame)}},{threshold:.4}).observe(cv);
});
})();

/* ---------- page /key : échange le jeton du lien contre la clé, affichée une seule fois ---------- */
(()=>{const P=document.getElementById('keypage');if(!P)return;
 const T=JSON.parse(P.dataset.t),API=window.HANGAR_API||'https://api.usehangar.ai',$=id=>document.getElementById(id);
 const token=(location.hash.match(/^#t=([\w-]{20,100})$/)||[])[1];
 history.replaceState(null,'',location.pathname);          // le jeton ne reste ni dans la barre d'adresse ni dans l'historique
 const bad=(h,p)=>{P.querySelector('h1').textContent=h;$('key-lead').textContent=p;$('key-start').hidden=true;$('key-bad').hidden=false};
 if(!token)return bad(T.bad,T.badp);
 const copy=(btn,get)=>btn.onclick=()=>{navigator.clipboard?.writeText(get()).catch(()=>{});const t=btn.textContent;btn.textContent='✓';setTimeout(()=>btn.textContent=t,1200)};
 $('key-go').onclick=async()=>{const b=$('key-go'),m=$('key-msg');b.disabled=true;m.className='msg';m.textContent=T.work;
  let r,j;try{r=await fetch(API+'/signup/confirm',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({token})});j=await r.json()}
  catch(e){m.className='msg err';m.textContent=T.net;b.disabled=false;return}
  if(r.status==429){m.className='msg err';m.textContent=T.busy;b.disabled=false;return}
  if(r.status==503){bad(T.closed,T.closedp);$('key-again').textContent=T.wl;return}
  if(!r.ok||!j.key){window.hgLog?.('warn','key confirmation rejected',{status:r.status});return bad(T.bad,T.badp)}
  const cmd=`claude mcp add hangar -e HANGAR_API_KEY=${j.key} -- npx -y @gethangar/mcp`;
  window.hgTrack?.('key_created');window.hgLog?.('info','api key issued',{max_vms:j.max_vms});P.querySelector('h1').textContent=T.ok;$('key-lead').hidden=true;$('key-start').hidden=true;$('key-done').hidden=false;
  $('key-val').textContent=j.key;$('key-cmd').textContent=cmd;
  $('key-limits').textContent=T.limits.replace('{n}',j.max_vms).replace('{m}',Math.round(j.lifetime_s/60))+(j.internet?'':' '+T.nonet);
  copy($('key-copy'),()=>j.key);copy($('key-copy2'),()=>cmd);
  addEventListener('beforeunload',e=>{e.preventDefault();e.returnValue=''})}})();

/* ---------- page /billing : passe une clé en Pro (Stripe Checkout) ou ouvre le portail d'abonnement ---------- */
(()=>{const P=document.getElementById('billpage');if(!P)return;
 const T=JSON.parse(P.dataset.t),API=window.HANGAR_API||'https://api.usehangar.ai',$=id=>document.getElementById(id);
 const fr=document.documentElement.lang==='fr',m=$('bill-msg');
 if(new URLSearchParams(location.search).get('done')){$('bill-done').hidden=false;history.replaceState(null,'',location.pathname)}
 const say=(t,err)=>{m.className='msg'+(err?' err':'');m.textContent=t};
 const go=async(path,body,btn)=>{const key=$('bill-key').value.trim();if(!key)return say(T.nokey,1);
  btn.disabled=true;say(T.work);let r,j;
  try{r=await fetch(API+path,{method:'POST',headers:{'content-type':'application/json',authorization:'Bearer '+key},body:JSON.stringify(body)});j=await r.json()}
  catch(e){btn.disabled=false;return say(T.net,1)}
  if(r.ok&&j.url&&/^https:\/\/(checkout|billing)\.stripe\.com\//.test(j.url)){window.hgTrack?.(path=='/billing/portal'?'billing_portal_opened':'billing_checkout_started',path=='/billing/portal'?{}:{packs:body.packs});return location.assign(j.url)}
  if(r.ok&&j.updated){window.hgTrack?.('billing_packs_updated',{packs:body.packs});btn.disabled=false;return say(T.updated.replace('{n}',j.max_vms))}
  window.hgLog?.('warn','billing request failed',{endpoint:path,status:r.status});btn.disabled=false;say(r.status==401?T.bad:T.err+(j&&j.error||r.status),1)};
 $('bill-form').onsubmit=e=>{e.preventDefault();go('/billing/checkout',{packs:+$('bill-packs').value,lang:fr?'fr':'en'},$('bill-go'))};
 $('bill-portal').onclick=()=>go('/billing/portal',{lang:fr?'fr':'en'},$('bill-portal'))})();

/* ---------- mesure d'audience : PostHog (région États-Unis), active par défaut, refus possible ----------
   Pas de bandeau. La mesure tourne sauf refus (lien de la page confidentialité, gardé dans localStorage hg_consent)
   ou signal « Global Privacy Control ». */
(()=>{const FR=document.documentElement.lang=='fr',KEY='hg_consent';
 const sensitive=/^\/(fr\/)?(key|billing)\b/.test(location.pathname);      // pages où une clé d'API est affichée ou saisie
 const local=/^(localhost|127\.|\[::1\])/.test(location.host)&&!/[?&]ph=1/.test(location.search);
 const clean=v=>typeof v=='string'?v.replace(/#.*$/,''):v;                 // jamais de fragment d'URL (jeton de confirmation)
 let choice=null;try{choice=localStorage.getItem(KEY)}catch(e){}
 if(navigator.globalPrivacyControl&&choice!='yes')choice='no';             // signal « Global Privacy Control » = refus
 const on=()=>choice!='no';
 const start=()=>{if(local||window.posthog)return;
  !function(t,e){var o,n,p,r;e.__SV||(window.posthog=e,e._i=[],e.init=function(i,s,a){function g(t,e){var o=e.split(".");2==o.length&&(t=t[o[0]],e=o[1]),t[e]=function(){t.push([e].concat(Array.prototype.slice.call(arguments,0)))}}(p=t.createElement("script")).type="text/javascript",p.crossOrigin="anonymous",p.async=!0,p.src=s.api_host.replace(".i.posthog.com","-assets.i.posthog.com")+"/static/array.js",(r=t.getElementsByTagName("script")[0]).parentNode.insertBefore(p,r);var u=e;for(void 0!==a?u=e[a]=[]:a="posthog",u.people=u.people||[],u.toString=function(t){var e="posthog";return"posthog"!==a&&(e+="."+a),t||(e+=" (stub)"),e},o="init capture register opt_out_capturing".split(" "),n=0;n<o.length;n++)g(u,o[n]);e._i.push([i,s,a])},e.__SV=1)}(document,window.posthog||[]);
 posthog.init('phc_zZYLaV58xKpsJsMeWyqcs3Nw3eR9rLF95iHBGonzce6B',{api_host:'https://us.i.posthog.com',defaults:'2025-05-24',
   persistence:'localStorage+cookie',person_profiles:'identified_only',disable_session_recording:true,disable_surveys:true,enable_heatmaps:false,
   capture_performance:false,capture_exceptions:!sensitive,autocapture:!sensitive,
   logs:{serviceName:'hangar-landing',environment:'production'},
   before_send:e=>{if(!e||!e.properties)return e;for(const k of['$current_url','$referrer','$pathname','$prev_pageview_pathname'])if(k in e.properties)e.properties[k]=clean(e.properties[k]);
    for(const g of['$set','$set_once'])if(e[g])for(const k in e[g])e[g][k]=clean(e[g][k]);return e}});
  posthog.register({site:'hangar',lang:document.documentElement.lang})};
 const forget=()=>{try{Object.keys(localStorage).filter(k=>/^(ph_|__ph_)/.test(k)).forEach(k=>localStorage.removeItem(k))}catch(e){}
  document.cookie.split('; ').map(c=>c.split('=')[0]).filter(n=>/^ph_/.test(n)).forEach(n=>{for(const d of['',';domain=.'+location.hostname.replace(/^www\./,'')])document.cookie=n+'=;path=/;max-age=0'+d})};
 const set=v=>{choice=v;try{localStorage.setItem(KEY,v)}catch(e){}
  if(v=='yes')start();else{forget();if(window.posthog)location.reload()}};
 const ask=()=>{if(document.querySelector('.consent'))return;const b=document.createElement('div');b.className='consent';b.setAttribute('role','dialog');b.setAttribute('aria-label',FR?'Mesure d’audience':'Audience measurement');
  b.innerHTML=FR?'<p>Nous mesurons quelles pages sont utiles, avec PostHog. Pas de publicité, pas d’enregistrement de votre écran. Vous pouvez refuser.</p><div><button type="button" data-v="no">Refuser</button><button type="button" data-v="yes">Accepter</button></div>'
   :'<p>We measure which pages are useful, with PostHog. No ads, no recording of your screen. You can refuse.</p><div><button type="button" data-v="no">Refuse</button><button type="button" data-v="yes">Accept</button></div>';
  b.onclick=e=>{const v=e.target.dataset&&e.target.dataset.v;if(!v)return;b.remove();set(v)};document.body.append(b)};
 if(on())start();else forget();                                            // en cas de refus, on efface aussi ce qui a pu être déposé avant
 document.addEventListener('click',e=>{if(e.target.closest('[data-consent]')){e.preventDefault();ask()}});
 window.hgTrack=(n,p)=>{try{if(on()&&window.posthog)posthog.capture(n,p)}catch(e){}}
 // Logs PostHog : uniquement les lignes émises via hgLog (pas de captureConsoleLogs), même règle que hgTrack
 window.hgLog=(lvl,msg,a)=>{try{if(on()&&window.posthog&&posthog.logger&&posthog.logger[lvl])posthog.logger[lvl](msg,a)}catch(e){}}})();
