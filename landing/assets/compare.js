/* Prix publics des autres fournisseurs, relevés sur leurs pages officielles le 2026-12-08.
   Chaque fonction renvoie le coût mensuel en USD pour : h heures de VM, n sessions, vcpu, gb, part de CPU active, pic de VM.
   Plan le moins cher qui couvre la charge, hors crédits d'essai ponctuels. À revérifier avant chaque mise à jour. */
window.HANGAR_COMPARE={show:true,rate:1.0846,date:'8 December 2026',dateFr:'8 décembre 2026',list:[
 {name:'boat',url:'https://boat.dev/pricing',cost:(h,n,vcpu,gb,busy,peak)=>{
   const rate=(vcpu<=2&&gb<=4)?0.018:0.036; // small 2 vCPU 4 GB, default 4 vCPU 8 GB, par heure
   const plans=[[20,20,200,100],[100,105,924,330],[250,268,1408,672],[500,545,2512,1150],[1000,1110,4720,1661],[2000,2250,8640,2400]];
   const p=plans.find(([,, starts,conc])=>starts>=n/30&&conc>=peak)||plans[plans.length-1];
   return p[0]+Math.max(0,h*rate-p[1])}},
 {name:'E2B',url:'https://e2b.dev/pricing',cost:(h,n,vcpu,gb)=>{
   const c=vcpu<=1?1:Math.ceil(vcpu/2)*2; return h*(c*0.0504+gb*0.0162)}},
 {name:'Daytona',url:'https://www.daytona.io/pricing',cost:(h,n,vcpu,gb)=>h*(Math.max(1,Math.ceil(vcpu))*0.0504+Math.max(1,gb)*0.0162)},
 {name:'Modal',url:'https://modal.com/pricing',cost:(h,n,vcpu,gb)=>Math.max(0,h*(vcpu/2*0.00003942*3600+gb*0.00000667*3600)-30)},
 {name:'Vercel',url:'https://vercel.com/docs/sandbox/pricing',cost:(h,n,vcpu,gb,busy)=>{
   const c=vcpu<=1?1:Math.ceil(vcpu/2)*2; return 20+Math.max(0,h*(c*busy*0.128+c*2*0.0212)+n*0.6e-6-20)}},
 {name:'Cloudflare',url:'https://developers.cloudflare.com/containers/pricing/',cost:(h,n,vcpu,gb,busy)=>5+Math.max(0,h*vcpu*busy*0.072-6.25*0.072)+Math.max(0,h*gb*0.009-25*0.009)},
]};
