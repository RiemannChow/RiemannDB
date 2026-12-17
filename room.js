// Orthographic reconstruction for the demo. Units here are illustration units.
// The point samples are seeded so every device sees the same room.
(() => {
  const canvas = document.querySelector("#room");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const scale = 2;
  canvas.width = 660 * scale;
  canvas.height = 410 * scale;
  ctx.scale(scale, scale);
  let seed = 7;
  const rand = () => ((seed = (Math.imul(1664525, seed) + 1013904223) >>> 0) / 4294967296);
  const project = (x,y,z) => [312 + .88*(x-y), 102 + .43*(x+y)-z];
  const ink = "#29352f", orange = "#f84e10";
  const path = (points, stroke, fill, width = .7) => {
    ctx.beginPath();
    points.forEach(([x,y,z],i) => {
      const p=project(x,y,z);
      if(i) ctx.lineTo(...p); else ctx.moveTo(...p);
    });
    if(fill) { ctx.closePath(); ctx.fillStyle=fill; ctx.fill(); }
    if(stroke) { ctx.lineWidth=width; ctx.strokeStyle=stroke; ctx.stroke(); }
  };
  const dot = (x,y,z,color,size,opacity) => {
    const [u,v] = project(x,y,z);
    ctx.fillStyle=color;
    ctx.globalAlpha=opacity;
    ctx.fillRect(u-size/2, v-size/2, size, size);
    ctx.globalAlpha=1;
  };
  // The surface is a parallelogram with edges a and b.
  function face(p,a,b,fill,shade,step=2.3,tint=ink,edge="#4c554e70") {
    const at=(i,j)=>p.map((v,k)=>v+i*a[k]+j*b[k]);
    path([p,at(1,0),at(1,1),at(0,1),p],edge,fill,.6);
    const u=Math.hypot(...a)/step, v=Math.hypot(...b)/step;
    for(let i=0;i<=u;i++) for(let j=0;j<=v;j++) {
      const noise=rand()<.065?5:.65;
      const pt=at((i+noise*(rand()-.5))/u, (j+noise*(rand()-.5))/v);
      dot(...pt,tint,.45+rand()*1.2,shade*(.4+rand()*.6));
    }
  }
  const ivory=["#f5f5ef","#e2e4db","#cfd4cb"];
  const grey=["#e7e8e0","#ced3ca","#aeb7ae"];
  const dark=["#8b958b","#59675f","#48534e"];
  const rust=["#ff8952","#fc6128","#e94e16"];
  function box(x,y,z,w,d,h,c=ivory,density=.48) {
    const a=[w,0,0], b=[0,d,0], up=[0,0,h];
    face([x+w,y,z],b,up,c[2],density+.18);
    face([x,y+d,z],a,up,c[1],density+.08);
    face([x,y,z+h],a,b,c[0],density,2.35);
  }
  function shadow(x,y,w,d,blur=9) {
    ctx.save(); ctx.filter='blur('+blur+'px)';
    path([[x,y,0],[x+w,y,0],[x+w,y+d,0],[x,y+d,0]],null,"#38473842");
    ctx.restore();
  }
  function cylinder(x,y,z,r,h,c) {
    const ring=(height)=>Array.from({length:81},(_,i)=>{
      const t=i*Math.PI/40;
      return [x+Math.cos(t)*r,y+Math.sin(t)*r,z+height];
    });
    path([...ring(h).slice(0,41), ...ring(0).slice(0,41).reverse()],ink,c[2]);
    path([...ring(h).slice(70), ...ring(0).slice(70).reverse()],null,c[2]);
    path(ring(h),ink,c[0]);
    for(let i=0;i<r*r*.7;i++) {
      const t=rand()*Math.PI*2,q=Math.sqrt(rand())*r;
      dot(x+q*Math.sin(t),y+q*Math.cos(t),z+h,ink,1,rand()*.75);
    }
  }
  function plant(x,y,z,s) {
    cylinder(x,y,z,s*.22,s*.35,grey);
    for(let i=0;i<28;i++) {
      const a=i*2.4, dx=Math.cos(a),dy=Math.sin(a);
      const R=s*(.18+rand()*.52), H=s*(1.8-R/s*1.7);
      const leaf=t=>[x+R*t*dx,y+R*t*dy,z+s*.3+H*(t*1.6-t*t*.6)];
      const p=leaf(.74), q=s*(rand()*.09+.04);
      path([leaf(0),leaf(.44),leaf(.67)], "#4c584f",null,.6);
      path([leaf(.42),[p[0]-q*dy,p[1]+q*dx,p[2]+3],leaf(1),
        [p[0]+q*dy,p[1]-q*dx,p[2]-2]],"#36493f",i%3?"#93a195":"#53675d",.55);
      for(let k=0;k<50;k++) {
        const pp=leaf(.35+.65*rand());
        dot(pp[0]+q*(rand()-.5),pp[1]+q*(rand()-.5),pp[2],ink,1.1,rand()*.7);
      }
    }
  }
  // A faint scan beyond the edges gives the map an open perimeter.
  for(let i=0;i<5200;i++){
    const x=rand()*450-36, y=rand()*388-36;
    const dist=Math.max(0,-x,-y,x-365,y-315);
    if(rand()>dist/36) dot(x,y,rand()*5,ink,.5+rand(),.14+rand()*.19);
  }
  face([0,0,0],[365,0,0],[0,315,0],"#f0f1eb",.30,3.15,ink,"#77847f7a");
  for(let j=0;j<315;j+=22) path([[0,j,0],[365,j,0]],"#41504428",null,.55);
  for(let j=0;j<365;j+=44) path([[j,0,0],[j,315,0]],"#41504422",null,.55);
  // Partial walls, an open door, a window and a framed print.
  const wall = "#e8ebe4cf";
  face([0,0,0],[0,152,0],[0,0,96],wall,.45,2.4);
  face([0,238,0],[0,77,0],[0,0,96],wall,.4,2.4);
  face([0,0,0],[365,0,0],[0,0,96],"#f3f3eddb",.36,2.5);
  for(const x of [0,152,238,315])box(-1,x,0,4,3,98,grey);
  for(const y of [0,238]) box(0,y,0,4,y?77:152,5,grey);
  box(0,0,0,365,4,5,grey);
  box(4,17,25,2,105,62,dark);
  for(let i=0;i<3;i++)box(7,20+34*i,28,2,30,56,ivory,.16);
  box(4,13,21,10,116,4);
  box(195,4,63,67,2,41,dark);
  box(198,6,65,61,1,36,ivory,.18);
  for(let i=0;i<900;i++) {
    const a=rand()*Math.PI*2,r=rand()*13;
    dot(229+Math.cos(a)*r,7,83+Math.sin(a)*r,ink,1.2,.5);
  }
  shadow(149,86,168,141,3);
  face([140,78,1],[171,0,0],[0,144,0],"#e3e5dc",.34,2.1);
  for(let i=0;i<5;i++) {
    const x=144+i*2, y=82+i*2;
    path([[x,y,1],[455-x,y,1],[455-x,300-y,1],[x,300-y,1],[x,y,1]],"#5a685e77",null,.6);
  }
  shadow(13,20,105,74);
  plant(67,46,0,52);
  shadow(134,28,185,65);
  // Sofa, three seat cushions and two pillows.
  for(const x of [132,291]) for(const y of [21,75]) box(x,y,0,6,6,11,dark);
  box(122,14,8,184,73,14,grey);
  box(124,14,22,180,14,38,ivory);
  for(let i=0;i<3;i++){
    box(135+53*i,30,22,51,57,10);
    box(135+53*i,22,32,51,15,30);
  }
  for(const x of [122,294]) box(x,16,19,12,73,26,grey);
  box(139,39,32,29,12,24,dark);
  box(259,39,32,29,12,24,grey);
  shadow(316,23,40,38);
  box(315,21,0,38,36,35);
  cylinder(334,39,35,8,3,dark);
  cylinder(334,39,38,1,23,dark);
  cylinder(334,39,61,13,16,ivory);
  // Coffee table and books.
  shadow(192,121,96,54,5);
  for(const x of [183,268]) for(const y of [117,160])box(x,y,1,4,4,21,dark);
  box(178,112,22,100,57,5,ivory,.35);
  box(242,119,27,24,31,3,dark);
  box(240,122,30,22,29,3,ivory);
  cylinder(262,157,27,5,8,grey);
  shadow(18,258,52,49);
  box(13,251,0,45,54,38,grey);
  box(11,249,38,49,58,4);
  box(58,255,19,1,46,16);
  box(58,255,3,1,46,14);
  plant(28,262,42,19);
  shadow(328,112,31,31);
  plant(335,124,0,36);
  // Range arcs and the robot.
  const arc=Array.from({length:60},(_,i)=>(i-18)*.043);
  for (const r of [37,46,55,64]) {
    for(const t of arc) dot(243+r*Math.sin(t),258-r*Math.cos(t),1,ink,1.4,.49);
  }
  shadow(227,241,44,41,4);
  cylinder(243,258,0,23,10,dark);
  cylinder(243,258,10,23,5,ivory);
  cylinder(243,258,15,9,5,dark);
  cylinder(243,258,20,8,2,rust);
  // Positions of the three observations match the interactive markers.
  const trail=[[44,286,42],[81,249,6],[122,206,6],[176,193,6],[211,144,29]];
  ctx.setLineDash([4,4]);
  path(trail,orange,null,1.9);
  ctx.setLineDash([]);
  document.querySelectorAll(".pin").forEach((pin,i)=>{
    const [x,y]=project(...trail[i*2]);
    pin.style.left=x/660*100+"%";
    pin.style.top=y/410*100+"%";
  });
})();
