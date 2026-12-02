'use strict';
// Coordinates in the scene recipes are in millimetres, as on the printed twin.
// The positive z axis of the compositions faces the home camera.
(function (root) {
    const BACKDROPS = Object.freeze([
        {id: 'studio', label: '暖雅书桌', icon: '📚'},
        {id: 'garden', label: '东湖花园', icon: '🌸'},
        {id: 'snow', label: '冬日雪地', icon: '❄️'},
        {id: 'sunset', label: '黄鹤晚霞', icon: '🌅'},
        {id: 'night', label: '星夜书房', icon: '🌙'}
    ].map(Object.freeze));
    const TAU = Math.PI * 2;
    const yaw = .36, cs = Math.cos(yaw), sn = Math.sin(yaw);
    const orient = ([x, y, z]) => [cs * x + sn * z, y, -sn * x + cs * z];
    const rgb = hex => [16, 8, 0].map(shift => ((hex >> shift) & 255) / 255);
    const diff = (a, b) => a.map((n, i) => n - b[i]);
    const cross = (a, b) => [a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0]];
    const unit = a => { const d = Math.hypot(...a) || 1; return a.map(n => n / d); };
    function random(seed) {
        return () => { seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0; return seed / 4294967296; };
    }

    // Each recipe bakes into one interleaved vertex buffer. Material IDs select
    // surface finishes in the world shader without splitting a tree into draws.
    const MATTE = 0, WOOD = 1, MEADOW = 2, SNOW = 3, WATER = 4, STONE = 5, GLOW = 6, METAL = 7, BLOSSOM = 8;
    class Mesh {
        constructor(seed) { this.vertices = []; this.rand = random(seed); }
        tri(a, b, c, color, mat = MATTE, normals) {
            const flat = normals ? null : orient(unit(cross(diff(b, a), diff(c, a))));
            const tint = rgb(color);
            for (const [i, p] of [a, b, c].entries()) {
                this.vertices.push(...orient(p), ...(normals ? orient(normals[i]) : flat), ...tint, mat);
            }
        }
        quad(a, b, c, d, color, mat) {
            this.tri(a, b, c, color, mat);
            this.tri(a, c, d, color, mat);
        }
        box(x, y, z, w, h, d, color, mat = MATTE, turn = 0) {
            const pts = [];
            for (const v of [0, h]) for (const t of [-1, 1]) for (const s of [-1, 1]) {
                const u = s*w/2, k = t*d/2;
                pts.push([x + u*Math.cos(turn) + k*Math.sin(turn), y+v, z+k*Math.cos(turn)-u*Math.sin(turn)]);
            }
            for (const f of [[4,6,7,5],[0,1,3,2],[2,3,7,6],[1,0,4,5],[0,2,6,4],[3,1,5,7]]) {
                this.quad(...f.map(i => pts[i]), color, mat);
            }
        }
        tube(a, b, r, end, color, mat = MATTE, sides = 16) {
            const axis = unit(diff(b, a));
            const u = unit(cross(Math.abs(axis[1]) > .9 ? [0,0,1] : [0,1,0], axis));
            const v = cross(axis, u);
            const radial = i => u.map((n, j) => n*Math.cos(i*TAU/sides) + v[j]*Math.sin(i*TAU/sides));
            const offset = (p,n,k) => p.map((e,j) => e+n[j]*k);
            const slope = (r-end)/(Math.hypot(...diff(b,a)) || 1);
            for (let i=0; i<sides; i++) {
                const n = radial(i), m = radial(i+1);
                const lo = offset(a,n,r), next = offset(a,m,r), hi = offset(b,n,end), last = offset(b,m,end);
                const n1 = unit(offset(n,axis,slope)), n2 = unit(offset(m,axis,slope));
                if (r) this.tri(lo,next,hi,color,mat,[n1,n2,n1]);
                if (end) this.tri(next,last,hi,color,mat,[n2,n2,n1]);
                if (end) this.tri(b,hi,last,color,mat);
                if (r) this.tri(a,next,lo,color,mat);
            }
        }
        round(x,y,z,r,end,h,color,mat,sides) {
            this.tube([x,y,z],[x,y+h,z],r,end,color,mat,sides);
        }
        // Staggered latitude rings give a hand-cut silhouette without aligned seams.
        stone(x,y,z,rx,ry,rz,color,mat = MATTE, sides = 9) {
            const rings = [], phase = this.rand()*TAU;
            for (let j=0; j<=5; j++) {
                const lat = Math.PI*j/5;
                rings[j] = [];
                for (let i=0; i<sides; i++) {
                    const t = phase + (i + (j%2)*.45)*TAU/sides;
                    const k = Math.sin(lat) * (.92+.14*this.rand());
                    rings[j].push([x+rx*Math.cos(t)*k,y-ry*Math.cos(lat),z+rz*Math.sin(t)*k]);
                }
            }
            for (let j=0; j<5; j++) for (let i=0; i<sides; i++) {
                const k = (i+1)%sides;
                const [a,b,c,d] = [rings[j][i],rings[j+1][i],rings[j+1][k],rings[j][k]];
                if (j<4) this.tri(a,b,c,color,mat);
                if (j>0) this.tri(a,c,d,color,mat);
            }
        }
    }

    function books(m,x,y,z,scale) {
        const colors = [0x294f55,0xb96d48,0x547567];
        for (let i=0; i<3; i++) {
            const a = [-.1,.13,-.04][i], w = (44-i*3)*scale, d=(29-i)*scale, h=5.5*scale;
            const cover = colors[i];
            m.box(x,y,z,w,scale,d,cover,MATTE,a);
            m.box(x,y+scale,z,w-1.6*scale,h,d-1.3*scale,0xe6d4ab,MATTE,a);
            m.box(x,y+h+scale,z,w,scale,d,cover,MATTE,a);
            const px = x-w*.5*Math.cos(a), pz = z+w*.5*Math.sin(a);
            m.box(px,y,pz,2*scale,h+scale*2,d,cover,MATTE,a);
            if (i===1) m.box(x+7*scale,y+h,z+d*.46,3*scale,.6*scale,9*scale,0xbd4341,MATTE,a);
            y += h+2*scale;
        }
        return y;
    }

    function studio(m) {
        // An oak worktop, turned presentation plinth and a tall workshop sash.
        m.box(0,-19,0,570,13,345,0xb58461,WOOD);
        m.round(0,-6,0,81,84,2,0x8f5f41,WOOD,80);
        m.round(0,-4,0,84,84,1,0xc69b61,METAL,80);
        m.round(0,-3,0,84,81,2.6,0xd9ae7f,WOOD,80);
        for (const x of [-360,-158,127,330]) m.box(x,1,-300,7,255,8,0xc8b697);
        m.box(0,-45,-302,840,46,14,0x83998b);
        m.box(0,1,-302,840,5,15,0xb69d72,WOOD);
        m.box(0,115,-304,840,3,6,0xc9bda3);
        const top = books(m,-85,-6,-50,.95);
        // Wheel-thrown celadon cup, dark tea, and a loop handle.
        m.round(-88,top,-51,7,10,12,0x83b2a5);
        m.round(-88,top+12,-51,10,10,.9,0xe2e5cb);
        m.round(-88,top+13,-51,8.8,8.8,.2,0x61432e);
        let last = [-79,top+11,-51];
        for (let i=1;i<=9;i++) {
            const t = i*Math.PI/9, next = [-79+5*Math.sin(t),top+7+4*Math.cos(t),-51];
            m.tube(last,next,1.45,1.45,0x92bcae); last=next;
        }
        // Eucalyptus cuttings in a speckled stoneware bud vase.
        const vaseX=103,vaseZ=-95;
        m.round(vaseX,-6,vaseZ,6,10,9,0xd1a68c);
        m.round(vaseX,3,vaseZ,10,5,8,0xe0bb9f);
        m.round(vaseX,11,vaseZ,5,4,3,0xe4c7aa);
        for(let i=0;i<6;i++) {
            const t=i*2.4, reach=11+4*m.rand(), h=22+18*m.rand();
            const top=[vaseX+Math.cos(t)*reach,14+h,vaseZ+Math.sin(t)*reach];
            m.tube([vaseX,13,vaseZ],top,.65,.3,0x737e61,MATTE,5);
            for(let j=2;j<8;j++) {
                const k=j/8,side=j%2?1:-1;
                const leaf=[vaseX+(top[0]-vaseX)*k+side*2,14+h*k,vaseZ+(top[2]-vaseZ)*k];
                m.stone(...leaf,3.5,1.8,2.1,j%3?0x7e9b84:0xa3b59a,MATTE,6);
            }
        }
        mountains(m,850,-20,120,0xa0b9a2,2.7);
        // Articulated brass lamp with an enamel bell and luminous parchment liner.
        const brass=0xc89c58;
        m.round(79,-6,-60,16,14,4,0x35554e);
        m.round(79,-2,-60,13,12,2,brass,METAL);
        m.tube([79,0,-60],[84,68,-63],2.2,1.8,brass,METAL);
        m.tube([84,68,-63],[61,81,-58],1.9,1.6,brass,METAL);
        m.stone(84,68,-63,3,3,3,brass,METAL);
        m.tube([62,77,-58],[61,82,-58],3.2,2.4,brass,METAL);
        const mouth=[58,64,-56], neck=[62,77,-58];
        m.tube(mouth,neck,15,4,0x53766a);
        m.tube([57.7,63,-55.8],mouth,15.2,15.2,brass,METAL);
        m.tube([57.6,62.7,-55.7],[57.7,63,-55.8],13.9,13.9,0xffe4a4,GLOW);
    }

    function terrainHeight(x,z,snow) {
        const edge=Math.min(1,Math.max(0,(Math.hypot(x,z)-40)/65));
        return -.65+edge*((snow?8:4)*Math.sin(x*.021+z*.012)+(snow?6:3)*Math.cos(z*.031-x*.009));
    }
    function terrain(m,snow) {
        const n=46, pts=[];
        const coord=i=> {const t=i/n*2-1; return 180*t+770*t*t*t;};
        for (let i=0;i<=n;i++) {
            pts[i]=[];
            for (let j=0;j<=n;j++) {
                const x=coord(i),z=coord(j);
                pts[i].push([x,terrainHeight(x,z,snow),z]);
            }
        }
        const color=snow?0xd7e8ed:0x83ae79;
        for (let i=0;i<n;i++) for (let j=0;j<n;j++) {
            m.quad(pts[i][j],pts[i][j+1],pts[i+1][j+1],pts[i+1][j],color,snow?SNOW:MEADOW);
        }
    }

    // Closed ridgelines keep their parallax and silhouettes throughout an orbit.
    function mountains(m,radius,base,lift,color,phase) {
        const levels=[[],[],[]], steps=110;
        for(let i=0;i<steps;i++) {
            const t=i/steps*TAU;
            const crest=.51+.23*Math.sin(7*t+phase)+.16*Math.cos(12*t-phase)+.10*Math.sin(23*t);
            for (let j=0;j<3;j++) {
                const r=radius*(.7+j*.15)+12*Math.cos(9*t+j);
                levels[j].push([Math.sin(t)*r,base+lift*crest*[0,.47,1][j],Math.cos(t)*r]);
            }
        }
        for(let j=0;j<2;j++) for(let i=0;i<steps;i++) {
            const k=(i+1)%steps;
            m.quad(levels[j][i],levels[j+1][i],levels[j+1][k],levels[j][k],color);
        }
    }
    function cherry(m,x,z,s,lean) {
        const y=terrainHeight(x,z,false);
        const p=(dx,dy,dz)=>[x+dx*s,y+dy*s,z+dz*s];
        const fork=p(lean,38,0);
        m.tube(p(0,-1,0),p(-lean*.25,18,2),5.8*s,4.5*s,0x735348);
        m.tube(p(-lean*.25,18,2),fork,4.5*s,3.5*s,0x785647);
        const pink=[0xef9dae,0xf3b3bc,0xffc9ce,0xfbd6d0,0xffe4d5];
        for (let i=0;i<8;i++) {
            const t=i*2.4, span=13+8*m.rand();
            const elbow=p(lean+Math.cos(t)*span,49+i*1.6,Math.sin(t)*span);
            const tip=p(lean+Math.cos(t)*(span+9),56+i*2,Math.sin(t)*(span+8));
            m.tube(fork,elbow,2.8*s,1.6*s,0x795547);
            m.tube(elbow,tip,1.6*s,.7*s,0x89634d);
            for (let k=0;k<4;k++) {
                const u=k*2.4+i, cx=tip[0]+Math.cos(u)*8*s, cy=tip[1]+m.rand()*5*s, cz=tip[2]+Math.sin(u)*8*s;
                m.stone(cx,cy,cz,(11+3*m.rand())*s,(6+4*m.rand())*s,12*s,pink[(i+k)%5],BLOSSOM);
                // Small bright sprays break the faceted canopy at its outer edge.
                for(let b=0;b<4;b++) {
                    const a=m.rand()*TAU;
                    const bx=cx+Math.cos(a)*10*s,bz=cz+Math.sin(a)*10*s;
                    for(let petal=0;petal<5;petal++) {
                        const t=petal*TAU/5, dx=Math.cos(t)*s, dz=Math.sin(t)*s;
                        m.quad([bx,cy+2*s,bz],[bx+dx-dz*.6,cy+3*s,bz+dz+dx*.6],
                            [bx+dx*2,cy+3.4*s,bz+dz*2],[bx+dx+dz*.6,cy+3*s,bz+dz-dx*.6],pink[3+b%2],BLOSSOM);
                    }
                }
            }
        }
    }
    function garden(m) {
        terrain(m,false);
        mountains(m,690,-16,115,0x689789,.8);
        mountains(m,920,-9,165,0x8ab5aa,2);
        for(const [x,z,s,lean] of [[-115,-109,1.46,8],[124,-145,1.62,-5],[-231,-235,1.5,3],[221,-258,1.3,-7],[-55,-315,1.6,3],[219,105,1.2,4],[-188,114,1.45,3]]) cherry(m,x,z,s,lean);
        for(let i=0;i<13;i++) {
            const z=63-i*15, x=-50+17*Math.sin(z*.023)-Math.max(0,-z)*.24;
            m.stone(x,terrainHeight(x,z,false)+.7,z,9+m.rand()*3,2.2,6.5, i%2?0xafb29b:0x9fa999,STONE);
        }
        for(let i=-4;i<=4;i++) {
            const x=i*35, z=-96-Math.cos(i*.5)*12, y=terrainHeight(x,z,false);
            m.box(x,y-1,z,4,20,4,0x90785c,WOOD);
            m.round(x,y+18,z,3.1,.6,3,0xb59a6e,METAL,6);
            if(i<4) for(const h of [6,15]) {
                const zn=-96-Math.cos((i+1)*.5)*12;
                m.tube([x,y+h,z],[x+35,terrainHeight(x+35,zn,false)+h,zn],1.25,1.25,0xa48b68,WOOD,8);
            }
        }
        const x=69,z=-49,y=terrainHeight(x,z,false);
        m.round(x,y-1,z,9,7,4,0x82928a,STONE,8);
        m.round(x,y+3,z,4,3.4,15,0x9eaaa0,STONE,8);
        m.round(x,y+18,z,7,9,3,0x83948b,STONE,6);
        m.box(x,y+21,z,10,10,10,0xffdb8a,GLOW);
        for(const sx of [-5,5]) for(const sz of [-5,5]) m.box(x+sx,y+21,z+sz,2,10,2,0x78877d);
        m.round(x,y+31,z,12,4,7,0x83968d,STONE,6);
        m.stone(x,y+39,z,3,4,3,0xa3afa0);
        // Folds of grass and small wildflowers around the clearing.
        for(let i=0;i<1150;i++) {
            const x=(m.rand()-.5)*450,z=(m.rand()-.5)*375;
            if(Math.hypot(x,z)<38 || Math.abs(x+50-17*Math.sin(z*.023)+Math.max(0,-z)*.24)<11) continue;
            const y=terrainHeight(x,z,false)-.5, h=2+m.rand()*3;
            m.tri([x-1,y,z],[x+1,y,z],[x+1,y+h,z+.6],i%3?0x779f6b:0xabc383);
            if(i%9===0) m.stone(x+1,y+h,z,.95,.65,.95,i%2?0xffdc9f:0xf9e7da,MATTE,5);
        }
    }

    function pine(m,x,z,h) {
        const y=terrainHeight(x,z,true), turn=m.rand()*TAU;
        m.round(x,y-2,z,h*.048,h*.025,h*.7,0x735d59,WOOD,7);
        // Paired scalloped bough and snow skirts follow the same drooping tips.
        for(let j=0;j<4;j++) {
            const r=h*(.245-j*.043), base=y+h*(.16+j*.195), top=base+h*(.42-j*.035);
            const ring=[], cap=[],n=12;
            for(let i=0;i<n;i++) {
                const a=i*TAU/n+turn+j*.34,k=i%2?.82:1;
                ring.push([x+Math.cos(a)*r*k,base+(i%2?2:-2),z+Math.sin(a)*r*k]);
                cap.push([x+Math.cos(a)*r*k*.97,base+h*(i%2?.14:.065),z+Math.sin(a)*r*k*.97]);
            }
            for(let i=0;i<n;i++) {
                const k=(i+1)%n;
                m.tri(ring[i],[x,top,z],ring[k],j%2?0x365e65:0x456872);
                m.tri(cap[i],[x,top+1,z],cap[k],j%2?0xcbdee7:0xe5eaed);
            }
        }
    }
    function snow(m) {
        terrain(m,true);
        mountains(m,670,-30,171,0x8d9eb6,.8);
        mountains(m,960,-25,237,0xa4aec9,2.5);
        for(let i=0;i<58;i++) {
            const t=m.rand()*TAU,r=210+m.rand()*285;
            pine(m,Math.cos(t)*r,Math.sin(t)*r,40+m.rand()*81);
        }
        pine(m,-96,-101,117); pine(m,-129,-69,80); pine(m,133,-148,112);
        const x=88,z=-143,y=terrainHeight(x,z,true);
        m.box(x,y-4,z,45,30,32,0x9f6952,WOOD);
        for(const dz of [-16,16]) m.tri([x-25,y+26,z+dz],[x,y+48,z+dz],[x+25,y+26,z+dz],0x996951);
        for(const side of [-1,1]) {
            const edge=x+side*29;
            const roof=[[edge,y+23,z-21],[edge,y+23,z+21],[x,y+48,z+21],[x,y+48,z-21]];
            if(side>0) roof.reverse();
            m.quad(...roof,0xedf1f5,SNOW);
            m.tube([edge,y+24,z+21],[x,y+48,z+21],1.5,1.6,0xe5eff6,SNOW,8);
        }
        m.box(x,y-1,z+16.4,6,16,1,0x6e5351,WOOD);
        m.box(x+13,y+36,z-4,5,17,5,0x765b5b);
        for(const dx of [-13,11]) {
            m.box(x+dx,y+7,z+16.2,10,12,1,0xffbf64,GLOW);
            m.box(x+dx,y+7,z+17,1,12,1,0x755446);
            m.box(x+dx,y+13,z+17,10,1,1,0x755446);
        }
        for(const [cx,cz] of [[-65,-18],[61,-34],[111,48]]) {
            for(let j=0;j<6;j++) {
                const x=cx+(m.rand()-.5)*13,z=cz+(m.rand()-.5)*10,y=terrainHeight(x,z,true),h=5+m.rand()*10;
                const tip=[x+(m.rand()-.5)*5,y+h,z],r=1+m.rand()*2.2;
                m.tube([x,y-1,z],tip,r,r*.85,0x98d0de,METAL,5);
                m.tube(tip,[tip[0],tip[1]+4,tip[2]],r*.85,0,0xcaf1ef,METAL,5);
            }
        }
    }

    function pagoda(m,x,y,z) {
        const tile=0x855440, gold=0xe5ad5c, red=0xa44938;
        m.box(x,y,z,59,6,54,0xb39986,STONE);
        for(let level=0;level<5;level++) {
            const r=34-level*3.7, base=y+6+level*19, body=r*.59, eave=base+13;
            m.box(x,base,z,body*2,13,body*2,red);
            for(const side of [-1,1]) for(const t of [-.9,-.44,0,.44,.9]) {
                m.box(x+t*body,base+.6,z+side*body,1.5,12,1.8,0xebbd79);
                m.box(x+side*body,base+.6,z+t*body,1.8,12,1.5,0xebbd79);
            }
            m.box(x,base,z,body*2+8,2,body*2+8,0x8b4f37);
            for(let side=0;side<4;side++) {
                const angle=side*Math.PI/2;
                const point=(u,v,h)=>[x+u*Math.cos(angle)+v*Math.sin(angle),h,z+v*Math.cos(angle)-u*Math.sin(angle)];
                const station=t=>[
                    point(t*r,r,eave+7*Math.pow(Math.abs(t),3)),
                    point(t*r*.66,r*.66,eave+2+2*t*t),
                    point(t*r*.34,r*.34,eave+(level===4?17:8))
                ];
                for(let j=0;j<8;j++) {
                    const a=station(j/4-1),b=station((j+1)/4-1);
                    m.quad(a[0],b[0],b[1],a[1],tile);
                    m.quad(a[1],b[1],b[2],a[2],0xa77040);
                    m.tube(a[0],b[0],.75,.75,gold,METAL,5);
                }
                const corner=station(1);
                m.tube(corner[0],corner[1],.9,.9,gold,METAL,5);
            }
        }
        m.round(x,y+111,z,9,0,11,gold,METAL,8);
        m.round(x,y+119,z,1.1,.5,8,gold,METAL,8);
    }
    function sunset(m) {
        m.box(0,-27,0,3200,1,3200,0x937987,WATER);
        mountains(m,1180,-42,184,0xa8889a,.35);
        mountains(m,910,-39,142,0x95798e,2.8);
        mountains(m,670,-41,99,0x83758d,1);
        m.stone(153,-26,-282,125,44,62,0x837779);
        for(let i=0;i<20;i++) {
            const x=153+(m.rand()-.5)*175;
            m.stone(x,1,-278+(m.rand()-.5)*36,16+m.rand()*12,10+m.rand()*10,16,0x695e69);
        }
        pagoda(m,148,15,-282);
        // Broad fitted limestone terrace with a slender brass nosing.
        m.round(0,-27,38,120,120,23,0xba9380,STONE,64);
        m.round(0,-4,38,121,121,1,0xdca96d,METAL,64);
        m.round(0,-3,38,121,119,2.6,0xe0bca2,STONE,64);
        for(const s of [-1,1]) {
            for(let j=0;j<4;j++) {
                const a=s*(.65+j*.25),x=Math.sin(a)*114,z=38-Math.cos(a)*114;
                m.box(x,-1,z,5,13,5,0xc49c84,STONE,a);
                m.round(x,12,z,3.8,3,2,0xd4b29b,STONE,8);
                if(j<3) {
                    const b=a+s*.25;
                    m.tube([x,8,z],[Math.sin(b)*114,8,38-Math.cos(b)*114],1.5,1.5,0xb88a65,METAL,8);
                }
            }
        }
    }
    function night(m) {
        m.round(0,-57,0,1100,1100,1,0x35495e,MATTE,80);
        mountains(m,700,-55,95,0x303b53,3);
        mountains(m,970,-44,137,0x455069,.5);
        m.round(0,-13,5,117,119,9,0x504049,WOOD,72);
        m.round(0,-4,5,119,119,1,0xc49963,METAL,72);
        m.round(0,-3,5,119,117,2.6,0x796055,WOOD,72);
        // Brass meridian arcs and fine inlaid graduation marks.
        for(const radius of [91,94]) for(let j=0;j<100;j++) {
            const a=j*TAU/100,b=(j+1)*TAU/100;
            const p=(t,r)=>[r*Math.cos(t),-.32,5+r*Math.sin(t)];
            m.quad(p(a,radius),p(b,radius),p(b,radius+.32),p(a,radius+.32),0xc49a67,METAL);
            if(radius===94) m.quad(p(a,radius),p(a+.004,radius),p(a+.004,radius+(j%5?2:4)),p(a,radius+(j%5?2:4)),0xc49a67,METAL);
        }
        books(m,-77,-.35,-48,.77);
        const x=-72,z=-4, paper=0xffcf92;
        m.round(x,-.4,z,11,10,4,0x664d44,WOOD);
        const profile=[[4,7],[7,10],[13,13],[24,13.5],[31,10],[34,7]];
        for(let i=1;i<profile.length;i++) {
            const [y,r]=profile[i-1],[h,end]=profile[i];
            m.round(x,y,z,r,end,h-y,paper,GLOW,28);
        }
        for(let i=0;i<profile.length;i++) {
            const [y,r]=profile[i]; m.round(x,y,z,r+.2,r+.2,.65,0xc08456,MATTE,28);
        }
        m.round(x,34,z,8,6,2,0x655044,METAL);
        let prev=[x-6,35,z];
        for(let i=1;i<=12;i++) {
            const a=i*Math.PI/12,p=[x-6*Math.cos(a),35+10*Math.sin(a),z];
            m.tube(prev,p,.6,.6,0xbd945c,METAL,6); prev=p;
        }
        for(let j=0;j<8;j++) {
            const a=j*TAU/8;
            for(let i=1;i<profile.length;i++) {
                const rib=([y,r])=>[x+(r+.1)*Math.cos(a),y,z+(r+.1)*Math.sin(a)];
                m.tube(rib(profile[i-1]),rib(profile[i]),.30,.30,0xc38b5e,MATTE,5);
            }
        }
        const pivot=[72,36,-53];
        for(let i=0;i<3;i++) {
            const a=i*TAU/3;
            m.tube([72+Math.cos(a)*12,-.4,-53+Math.sin(a)*12],pivot,1.2,2.3,0xab7953,WOOD);
        }
        m.stone(...pivot,4,4,4,0xc39861,METAL);
        const barrel=t=>[72+t*.77,40+t*.49,-53-t*.4];
        m.tube(barrel(-15),barrel(20),3.6,5.2,0x688385,METAL);
        for(const t of [-14,0,19]) m.tube(barrel(t),barrel(t+2),t>0?5.6:4.3,t>0?5.6:4.3,0xcba66b,METAL);
        m.tube(barrel(21),barrel(21.2),4.5,4.5,0x346271,METAL);
        m.tube(barrel(-21),barrel(-14),2.1,2.5,0x514851,METAL);
    }

    // Direction, key, sky fill, bounce, rim, horizon, zenith, luminous disc.
    function palette(build,dir,key,fill,bounce,rim,horizon,zenith,disc,sunDir,kind) {
        return {build,dir:unit(orient(dir)),key:rgb(key),fill:rgb(fill),bounce:rgb(bounce),
            rim:rgb(rim),horizon:rgb(horizon),zenith:rgb(zenith),disc:rgb(disc),sun:unit(orient(sunDir)),kind};
    }
    const worlds = {
        studio: palette(studio,[-.56,.83,.52],0xffe2b6,0xc4d4ce,0xa3877b,0xffeac4,0xf5d9b6,0x84b7bd,0xffe8bb,[-.36,.065,-1],0),
        garden: palette(garden,[-.6,.92,.46],0xffecce,0xc7dedc,0x8ca68c,0xffebd9,0xffe7d3,0x69b8c7,0xffeac6,[-.24,.055,-1],1),
        snow: palette(snow,[-.6,.49,.44],0xe5edff,0xbdd7eb,0x9baec5,0xe0fbff,0xd8c9d9,0x49698b,0xe7efff,[.28,.052,-1],2),
        sunset: palette(sunset,[-.78,.31,-.43],0xffbc82,0xf0c8b5,0xb499a7,0xffc17e,0xffcd98,0xaf6185,0xffdf8c,[-.30,.035,-1],3),
        night: palette(night,[.62,.66,-.39],0xabc9f3,0x9aabc6,0xae836c,0xbbd9ff,0x495e75,0x152642,0xffebc1,[-.28,.048,-1],4)
    };

    // Local practical lights use the same authored coordinates as their meshes.
    const practicals=[
        [[58,62,-56],0xffc17a,14], [[69,27,-49],0xffcf89,10],
        [[88,14,-126],0xffb269,17], [[0,0,0],0,0], [[-72,19,-4],0xffb16c,24]
    ];
    for(const env of Object.values(worlds)) {
        const [pos,color,radius]=practicals[env.kind];
        env.lamp=orient(pos); env.lampColor=rgb(color); env.haloRadius=radius;
    }

    const screenVertex = `
        attribute vec3 aPos;
        varying vec2 screen;
        void main(){ screen=aPos.xy; gl_Position=vec4(screen,0.99999,1.0); }`;
    const precision = `
        #ifdef GL_FRAGMENT_PRECISION_HIGH
        precision highp float;
        #else
        precision mediump float;
        #endif
    `;
    const skyFragment = precision + `
        varying vec2 screen;
        uniform mat4 view;
        uniform vec2 lens;
        uniform vec3 zenith,horizon,disc,sun;
        uniform float kind,time;
        uniform sampler2D noiseMap;
        float cloud(vec2 p) { return texture2D(noiseMap,p).r; }
        float stars(vec2 p) {
            vec2 cell=floor(p);
            vec3 jitter=texture2D(noiseMap,(cell+.5)/128.).gba;
            vec2 d=fract(p)-(.18+.64*jitter.xy);
            float radius=.055+.096*jitter.z;
            return (1.-smoothstep(radius*.33,radius,length(d)))*smoothstep(.77,.99,jitter.z)
                *(.83+.17*sin(time*1.1+jitter.x*50.));
        }
        void main() {
            vec3 ray=normalize(vec3(screen*lens,-1.)*mat3(view));
            float altitude=max(ray.y,0.);
            float grad=1.-exp(-6.2*(altitude+.033));
            vec3 sky=mix(horizon,zenith,grad);
            vec2 plane=ray.xz/(max(ray.y,-.02)+.19);
            float mist=cloud(plane*vec2(.085,.22)+vec2(.37,.11)+time*.00032);
            float high=cloud(plane*.17+vec2(.71,.31));
            float veil=smoothstep(.46,.70,mist*.76+high*.24)*exp(-altitude*2.);
            if(kind<3.5) sky=mix(sky,mix(horizon,vec3(1.),.47),veil*(kind==0.?.29:.58));
            float dist=length(ray-sun);
            float radius=kind==3.?.034:.025;
            float halo=exp(-dist*9.)*.34+exp(-dist*32.)*.34;
            if(kind==2. || kind==4.) {
                // Stereographic coordinates give a continuous field around the horizon.
                vec2 chart=ray.xz/(1.+max(-.85,ray.y));
                float galaxy=exp(-9.*abs(dot(ray,normalize(vec3(.37,1.,.17)))));
                sky+=vec3(.045,.068,.11)*galaxy*high*(kind==4.?1.:.45);
                sky+=vec3(.86,.92,1.)*(stars(chart*145.)+.48*stars(chart*273.+22.))
                    *smoothstep(-.04,.12,ray.y)*(kind==4.?1.:.4);
                float az=atan(ray.z,ray.x);
                float ribbon=.115+.065*sin(az*3.+.3)+.026*sin(az*9.+time*.07);
                float aurora=exp(-abs(ray.y-ribbon)*19.)*(.3+.7*cloud(ray.xz*.5+ray.yy*1.5));
                sky+=vec3(.025,.17,.115)*aurora*(kind==2.?1.:.32);
            }
            float body=1.-smoothstep(radius-.0013,radius+.0013,dist);
            if(kind==4.) {
                vec3 offset=normalize(cross(sun,vec3(0.,1.,0.)))*.015+vec3(0.,.006,0.);
                body*=smoothstep(radius*.86,radius*.97,length(ray-normalize(sun+offset)));
                halo*=.45;
            }
            sky=mix(sky,disc,halo*(kind==0.?.45:1.));
            sky=mix(sky,disc,body);
            gl_FragColor=vec4(sky,1.);
        }`;

    // A small light-space depth atlas per visited scene catches the silhouettes
    // of the actual printed shell, roof eaves, branches and tabletop props.
    function lightSpace(dir) {
        const right=unit(cross([0,1,0],dir)), up=cross(dir,right);
        const m=new Float32Array(16);
        for(let i=0;i<3;i++) {
            m[i*4]=right[i]/225;
            m[i*4+1]=up[i]/225;
            m[i*4+2]=-dir[i]/420;
        }
        m[15]=1;
        return m;
    }
    const depthVertex = `
        attribute vec3 aPos;
        uniform mat4 lightVP,model;
        void main(){ gl_Position=lightVP*model*vec4(aPos,1.); }`;
    const depthFragment = precision + `
        void main(){
            float d=gl_FragCoord.z*255.;
            gl_FragColor=vec4(floor(d)/255.,fract(d),0.,1.);
        }`;

    const worldVertex = `
        attribute vec3 aPos,aNormal;
        attribute vec4 aUv;
        uniform mat4 vp,lightVP;
        varying vec3 shadowUV;
        varying vec3 pos,normal;
        varying vec4 surface;
        void main(){ shadowUV=(lightVP*vec4(aPos,1.)).xyz*.5+.5; pos=aPos; normal=aNormal; surface=aUv; gl_Position=vp*vec4(pos,1.); }`;
    const worldFragment = precision + `
        varying vec3 pos,normal,shadowUV;
        varying vec4 surface;
        uniform vec3 eye,dir,key,fill,bounce,horizon,sun;
        uniform float kind,time;
        uniform sampler2D noiseMap,shadowMap;
        float visibleAt(vec2 offset,float depth) {
            vec2 packedDepth=texture2D(shadowMap,shadowUV.xy+offset/1024.).rg;
            return step(depth,dot(packedDepth,vec2(1.,1./255.)));
        }
        float visibility(float incidence) {
            if(any(lessThan(shadowUV,vec3(0.))) || any(greaterThan(shadowUV,vec3(1.)))) return 1.;
            float d=shadowUV.z-.0016-.0015*(1.-incidence);
            return .25*(visibleAt(vec2(-1.2,-.55),d)+visibleAt(vec2(.55,-1.2),d)
                +visibleAt(vec2(1.2,.55),d)+visibleAt(vec2(-.55,1.2),d));
        }
        void main(){
            float mat=surface.a;
            vec3 n=normalize(normal), v=normalize(eye-pos);
            vec2 p=vec2(.935897*pos.x-.352274*pos.z,.352274*pos.x+.935897*pos.z);
            float noise=texture2D(noiseMap,p*.008).r;
            vec3 base=surface.rgb;
            if(mat==1.) {
                vec2 grain=vec2(p.x*.0018,p.y*.04+pos.y*.013+noise*.08);
                float wood=texture2D(noiseMap,grain).r;
                base*=.88+.21*wood+.018*sin(grain.y*103.+wood*6.);
                if(kind==4.) base*=.86+.14*smoothstep(.03,.12,abs(fract((p.y+4.)/9.)-.5));
            } else if(mat==2.) base*=.72+.47*noise;
            else if(mat==3.) base=mix(base*vec3(.82,.90,1.),base*1.06,noise);
            else if(mat==5.) base*=.91+.14*texture2D(noiseMap,p*.045).r;
            float lambert=max(dot(n,dir),0.);
            float sunlit=visibility(lambert);
            vec3 light=mix(bounce,fill,n.y*.5+.5)*(.62+.08*sunlit)+key*lambert*(.13+.44*sunlit);
            vec3 color=base*light;
            if(mat==8.) {
                // Backlit petal clusters transmit peach light through the canopy.
                color=base*(.76+.22*max(n.y,0.)+.14*lambert);
                color+=vec3(.045,.014,.009)*max(dot(-n,dir),0.);
            }
            if(mat==7. || mat==3.) {
                float gloss=pow(max(dot(n,normalize(v+dir)),0.),mat==7.?32.:76.);
                color+=key*gloss*(mat==7.?.34:.17);
                if(mat==3.) color+=.13*smoothstep(.97,1.,texture2D(noiseMap,p*.14).a)*lambert;
            }
            if(mat==4.) {
                vec2 wave=vec2(p.x*.012,p.y*.062)+time*vec2(.007,.012);
                float water=texture2D(noiseMap,wave).r;
                float swell=texture2D(noiseMap,p*vec2(.004,.022)-time*.002).r;
                float ripple=sin(p.y*.45+7.*water+12.*swell+time*.75);
                float facing=dot(normalize(-v.xz),normalize(sun.xz));
                float path=exp(-max(0.,1.-facing)*165.);
                float sheen=smoothstep(.1,.92,ripple)*smoothstep(.29,.70,water);
                color=mix(vec3(.42,.45,.55),horizon*.92,.28+.34*swell);
                color+=vec3(.68,.40,.115)*path*(.09+sheen);
                color+=vec3(.12,.093,.086)*(water-.44)+vec3(.032)*ripple;

            }
            if(mat==6.) {
                color=base*(.98+.018*sin(time*1.4));
                if(kind==4.) {
                    float paper=.93+.045*cos(pos.y*2.5)+.025*noise;
                    color=mix(vec3(.90,.49,.24),base, .40+.60*max(dot(v,n),0.))*paper;
                }
            }
            if(mat==1. || mat==2. || mat==3. || mat==5.) {
                // Contact and directional penumbra are evaluated on the actual receiver.
                vec2 q=(pos.xz+dir.xz*7.)/vec2(34.,24.);
                float contact=exp(-dot(q,q)*1.75)*exp(-abs(pos.y)*.08)*max(0.,n.y);
                color*=mix(vec3(1.),bounce*.48,contact*.77);
                if(kind==0. || kind==4.) {
                    vec2 lamp=p-(kind==0.?vec2(58.,-56.):vec2(-72.,-4.));
                    color+=vec3(.26,.13,.036)*exp(-dot(lamp,lamp)/690.)*max(0.,n.y);
                }
            }
            float fog=1.-exp(-max(0.,length(pos-eye)-218.)*(kind==4.?.00135:.0015));
            gl_FragColor=vec4(mix(color,horizon,fog*.88),1.);
        }`;

    const particleVertex = `
        attribute vec3 aPos;
        uniform mat4 vp;
        uniform float time,kind,pixels;
        varying float phase;
        void main(){
            vec3 p=aPos;
            phase=p.x*.27+p.z*.13;
            if(kind==1. || kind==2.) {
                p.y=mod(p.y-time*(kind==1.?4.:7.)*(1.+.23*sin(phase)),159.)-2.;
                p.x+=sin(p.y*.065+phase)*3.+sin(time*.37+phase)*3.;
                p.z+=cos(p.y*.051+phase)*4.;
            } else {
                p.y=mod(p.y*.46+time*.9,85.)+4.+sin(time*.83+phase)*2.;
                p.x+=cos(time*.42+phase)*3.;
            }
            phase+=time*(kind==1.?1.3:.7);
            gl_Position=vp*vec4(p,1.);
            float diameter=kind==1.?2.4:(kind==2.?1.5:3.3);
            gl_PointSize=clamp(diameter*pixels/max(12.,gl_Position.w),1.,32.);
        }`;
    const particleFragment = precision + `
        varying float phase;
        uniform float kind;
        void main(){
            vec2 q=gl_PointCoord*2.-1.;
            vec3 tint=vec3(1.,.84,.53);
            float alpha;
            if(kind==1.) {
                vec2 axis=vec2(cos(phase),sin(phase));
                q=vec2(dot(q,axis),dot(q,vec2(-axis.y,axis.x))/(.37+.24*cos(phase)));
                alpha=(1.-smoothstep(.74,1.,length(q)))*.88;
                tint=mix(vec3(.98,.65,.72),vec3(1.,.88,.84),.5+.5*q.x);
            } else if(kind==2.) {
                alpha=(1.-smoothstep(.34,1.,length(q)))*.83;
                tint=vec3(.96,.98,1.);
            } else {
                float r=length(q);
                alpha=(exp(-4.*r*r)*(1.-smoothstep(.72,1.,r)))*(.68+.30*sin(phase));
                tint=mix(vec3(1.,.67,.28),vec3(1.,.98,.76),exp(-8.*r*r));
            }
            gl_FragColor=vec4(tint,alpha);
        }`;

    // Tileable, mipmapped cloud/grain noise plus three independent white-noise
    // channels for stars and snow. Built once, with no image or network dependency.
    function noiseTexture(gl) {
        const size=128, rand=random(541), pixels=new Uint8Array(size*size*4);
        const grids=[4,8,16,32].map(n=>({n,data:Float32Array.from({length:n*n},rand)}));
        const ease=t=>t*t*(3-2*t), lerp=(a,b,t)=>a+(b-a)*t;
        for(let y=0;y<size;y++) for(let x=0;x<size;x++) {
            let sum=0;
            for(let i=0;i<grids.length;i++) {
                const {n,data}=grids[i], u=x*n/size,v=y*n/size,a=Math.floor(u),b=Math.floor(v);
                const at=(dx,dy)=>data[((b+dy)%n)*n+(a+dx)%n];
                const f=ease(u-a);
                sum+=lerp(lerp(at(0,0),at(1,0),f),lerp(at(0,1),at(1,1),f),ease(v-b)) / (2**(i+1));
            }
            const k=(y*size+x)*4;
            pixels[k]=255*sum/.9375;
            for(let c=1;c<4;c++) pixels[k+c]=rand()*256;
        }
        const texture=gl.createTexture();
        gl.bindTexture(gl.TEXTURE_2D,texture);
        gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,size,size,0,gl.RGBA,gl.UNSIGNED_BYTE,pixels);
        gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR_MIPMAP_LINEAR);
        gl.generateMipmap(gl.TEXTURE_2D);
        return texture;
    }

    function createRenderer(gl,link,initial) {
        function program(vs,fs,names) {
            const id=link(gl,vs,fs), p={id};
            for(const name of names.split(' ')) p[name]=gl.getUniformLocation(id,name);
            return p;
        }
        function buffer(data) {
            const id=gl.createBuffer();
            gl.bindBuffer(gl.ARRAY_BUFFER,id);
            gl.bufferData(gl.ARRAY_BUFFER,new Float32Array(data),gl.STATIC_DRAW);
            return id;
        }
        function attribute(i,size,stride,offset) {
            gl.enableVertexAttribArray(i);
            gl.vertexAttribPointer(i,size,gl.FLOAT,false,stride,offset);
        }
        function positionsOnly(id,size) {
            gl.bindBuffer(gl.ARRAY_BUFFER,id);
            attribute(0,size,0,0);
            gl.disableVertexAttribArray(1);
            gl.disableVertexAttribArray(2);
        }
        const sky=program(screenVertex,skyFragment,'view lens zenith horizon disc sun kind time noiseMap');
        const world=program(worldVertex,worldFragment,'vp lightVP eye dir key fill bounce horizon sun kind time noiseMap shadowMap');
        const depth=program(depthVertex,depthFragment,'lightVP model');
        const halo=program(`
            attribute vec3 aPos;
            uniform mat4 vp;
            uniform vec3 lamp;
            uniform vec2 radius;
            varying vec2 uv;
            void main(){
                uv=aPos.xy;
                gl_Position=vp*vec4(lamp,1.);
                gl_Position.xy+=uv*radius;
            }`,precision+`
            varying vec2 uv;
            uniform vec3 tint;
            uniform float time;
            void main(){
                float d=dot(uv,uv);
                gl_FragColor=vec4(tint,(1.-smoothstep(.48,1.,d))*exp(-3.*d)*(.19+.011*sin(time)));
            }`,'vp lamp radius tint time');
        const particles=program(particleVertex,particleFragment,'vp time kind pixels');
        const overlay=program(screenVertex,precision+`
            varying vec2 screen;
            uniform sampler2D previous;
            uniform float opacity;
            void main(){ gl_FragColor=vec4(texture2D(previous,screen*.5+.5).rgb,opacity); }
        `,'previous opacity');
        const screen=buffer([-1,-1,3,-1,-1,3]), haloQuad=buffer([-1,-1,1,-1,-1,1,1,1]), noise=noiseTexture(gl);
        const rand=random(17), field=[];
        for(let i=0;i<144;i++) field.push((rand()-.5)*470,rand()*159,(rand()-.55)*460);
        const dots=buffer(field), meshes=new Map();
        const mapSize=1024, shadowFbo=gl.createFramebuffer(), shadowDepth=gl.createRenderbuffer();
        gl.bindRenderbuffer(gl.RENDERBUFFER,shadowDepth);
        gl.renderbufferStorage(gl.RENDERBUFFER,gl.DEPTH_COMPONENT16,mapSize,mapSize);
        gl.bindRenderbuffer(gl.RENDERBUFFER,null);
        const identity=new Float32Array([1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,1]);
        function updateShadow(mesh,frame) {
            if(mesh.pose===frame.pose) return;
            if(!mesh.shadow) {
                mesh.shadow=gl.createTexture();
                gl.bindTexture(gl.TEXTURE_2D,mesh.shadow);
                gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,mapSize,mapSize,0,gl.RGBA,gl.UNSIGNED_BYTE,null);
                gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.NEAREST);
                gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MAG_FILTER,gl.NEAREST);
                gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE);
                gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE);
            }
            gl.bindFramebuffer(gl.FRAMEBUFFER,shadowFbo);
            gl.framebufferTexture2D(gl.FRAMEBUFFER,gl.COLOR_ATTACHMENT0,gl.TEXTURE_2D,mesh.shadow,0);
            gl.framebufferRenderbuffer(gl.FRAMEBUFFER,gl.DEPTH_ATTACHMENT,gl.RENDERBUFFER,shadowDepth);
            gl.viewport(0,0,mapSize,mapSize);
            gl.clearColor(1,1,1,1); gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT);
            gl.useProgram(depth.id);
            gl.uniformMatrix4fv(depth.lightVP,false,mesh.lightVP);
            gl.uniformMatrix4fv(depth.model,false,identity);
            gl.bindBuffer(gl.ARRAY_BUFFER,mesh.id);
            attribute(0,3,40,0);
            gl.disableVertexAttribArray(1); gl.disableVertexAttribArray(2);
            gl.drawArrays(gl.TRIANGLES,0,mesh.count);
            frame.castShadow(depth.model);
            gl.bindFramebuffer(gl.FRAMEBUFFER,null);
            gl.viewport(0,0,gl.drawingBufferWidth,gl.drawingBufferHeight);
            mesh.pose=frame.pose;
        }
        function geometry(id) {
            if(!meshes.has(id)) {
                const m=new Mesh(7901+worlds[id].kind);
                worlds[id].build(m);
                meshes.set(id,{id:buffer(m.vertices),count:m.vertices.length/10,lightVP:lightSpace(worlds[id].dir)});
            }
            return meshes.get(id);
        }
        const motion=root.matchMedia?.('(prefers-reduced-motion: reduce)');
        let active=initial, desired=initial, outgoing=null, started=0;
        let elapsed=0,last=0,previous=null,width=0,height=0;
        function renderWorld(id,frame,drawCat,lighting) {
            const env=worlds[id], mesh=geometry(id);
            gl.depthMask(true);
            gl.enable(gl.DEPTH_TEST);
            gl.disable(gl.BLEND);
            updateShadow(mesh,frame);
            gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT);
            gl.activeTexture(gl.TEXTURE1);
            gl.bindTexture(gl.TEXTURE_2D,mesh.shadow);
            gl.activeTexture(gl.TEXTURE0);
            gl.bindTexture(gl.TEXTURE_2D,noise);
            gl.useProgram(world.id);
            gl.uniform1i(world.noiseMap,0); gl.uniform1i(world.shadowMap,1);
            gl.uniformMatrix4fv(world.lightVP,false,mesh.lightVP);
            gl.uniformMatrix4fv(world.vp,false,frame.vp);
            gl.uniform3fv(world.eye,frame.eye);
            for(const name of ['dir','key','fill','bounce','horizon','sun']) gl.uniform3fv(world[name],env[name]);
            gl.uniform1f(world.kind,env.kind);
            gl.uniform1f(world.time,elapsed);
            gl.bindBuffer(gl.ARRAY_BUFFER,mesh.id);
            attribute(0,3,40,0); attribute(1,3,40,12); attribute(2,4,40,24);
            gl.drawArrays(gl.TRIANGLES,0,mesh.count);

            gl.depthMask(false);
            positionsOnly(screen,2);
            gl.useProgram(sky.id);
            gl.uniformMatrix4fv(sky.view,false,frame.view);
            gl.uniform2f(sky.lens,1/frame.proj[0],1/frame.proj[5]);
            for(const name of ['zenith','horizon','disc','sun']) gl.uniform3fv(sky[name],env[name]);
            gl.uniform1f(sky.kind,env.kind);
            gl.uniform1f(sky.time,elapsed);
            gl.uniform1i(sky.noiseMap,0);
            gl.drawArrays(gl.TRIANGLES,0,3);
            gl.depthMask(true);
            drawCat(lighting);
            if(env.haloRadius>0) {
                positionsOnly(haloQuad,2);
                gl.useProgram(halo.id);
                gl.uniformMatrix4fv(halo.vp,false,frame.vp);
                gl.uniform3fv(halo.lamp,env.lamp); gl.uniform3fv(halo.tint,env.lampColor);
                gl.uniform2f(halo.radius,env.haloRadius*frame.proj[0],env.haloRadius*frame.proj[5]);
                gl.uniform1f(halo.time,elapsed);
                gl.enable(gl.BLEND); gl.blendFuncSeparate(gl.SRC_ALPHA,gl.ONE,gl.ZERO,gl.ONE);
                gl.depthMask(false);
                gl.drawArrays(gl.TRIANGLE_STRIP,0,4);
                gl.depthMask(true); gl.disable(gl.BLEND);
            }
            if(env.kind!==0) {
                positionsOnly(dots,3);
                gl.useProgram(particles.id);
                gl.uniformMatrix4fv(particles.vp,false,frame.vp);
                gl.uniform1f(particles.time,elapsed);
                gl.uniform1f(particles.kind,env.kind);
                gl.uniform1f(particles.pixels,gl.drawingBufferHeight*frame.proj[5]*.5);
                gl.enable(gl.BLEND); gl.blendFuncSeparate(gl.SRC_ALPHA,gl.ONE_MINUS_SRC_ALPHA,gl.ONE,gl.ONE_MINUS_SRC_ALPHA);
                gl.depthMask(false);
                gl.drawArrays(gl.POINTS,0,env.kind===2?144:64);
                gl.depthMask(true); gl.disable(gl.BLEND);
            }
        }
        // The resolved default framebuffer preserves canvas MSAA on both views.
        // Only transitions copy a frame. Both views always use the live orbit.
        function capture() {
            if(!previous) {
                previous=gl.createTexture();
                gl.bindTexture(gl.TEXTURE_2D,previous);
                gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR);
                gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE);
                gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE);
            } else gl.bindTexture(gl.TEXTURE_2D,previous);
            if(width!==gl.drawingBufferWidth || height!==gl.drawingBufferHeight) {
                width=gl.drawingBufferWidth; height=gl.drawingBufferHeight;
                gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,width,height,0,gl.RGBA,gl.UNSIGNED_BYTE,null);
            }
            gl.copyTexSubImage2D(gl.TEXTURE_2D,0,0,0,0,0,width,height);
        }
        return {
            destroy() {
                for(const mesh of meshes.values()) {
                    gl.deleteBuffer(mesh.id); gl.deleteTexture(mesh.shadow);
                }
                for(const id of [screen,haloQuad,dots]) gl.deleteBuffer(id);
                gl.deleteTexture(noise); gl.deleteTexture(previous);
                gl.deleteFramebuffer(shadowFbo); gl.deleteRenderbuffer(shadowDepth);
                for(const p of [sky,world,depth,particles,halo,overlay]) gl.deleteProgram(p.id);
                meshes.clear();
            },
            setScene(id) { desired=id; },
            moving() { return desired!==active || outgoing!==null || !motion?.matches; },
            draw(frame,drawCat) {
                const now=frame.now;
                if(!motion?.matches && last) elapsed+=Math.min(.1,(now-last)/1000);
                last=now;
                if(outgoing && now-started>=600) outgoing=null;
                if(active!==desired && !outgoing) {
                    outgoing=active; active=desired; started=now;
                }
                if(motion?.matches) { active=desired; outgoing=null; }
                const env=worlds[active];
                let lighting=env, fade=1;
                if(outgoing) {
                    const t=Math.min(1,(now-started)/600);
                    fade=t*t*(3-2*t);
                    lighting={};
                    for(const k of ['dir','key','fill','bounce','rim','lamp','lampColor']) {
                        lighting[k]=worlds[outgoing][k].map((v,i)=>v+(env[k][i]-v)*fade);
                    }
                    renderWorld(outgoing,frame,drawCat,lighting);
                    capture();
                }
                renderWorld(active,frame,drawCat,lighting);
                if(outgoing) {
                    gl.disable(gl.DEPTH_TEST); gl.depthMask(false);
                    gl.enable(gl.BLEND);
                    gl.blendFuncSeparate(gl.SRC_ALPHA,gl.ONE_MINUS_SRC_ALPHA,gl.ONE,gl.ONE_MINUS_SRC_ALPHA);
                    gl.useProgram(overlay.id);
                    gl.bindTexture(gl.TEXTURE_2D,previous);
                    gl.uniform1i(overlay.previous,0);
                    gl.uniform1f(overlay.opacity,1-fade);
                    positionsOnly(screen,2);
                    gl.drawArrays(gl.TRIANGLES,0,3);
                    gl.disable(gl.BLEND); gl.depthMask(true); gl.enable(gl.DEPTH_TEST);
                }
            }
        };
    }

    function valid(id) { return Object.prototype.hasOwnProperty.call(worlds,id); }
    let backdropOwner=null;
    function createBackdrop(canvas) {
        let current='studio',alive=true;
        const owner={};
        function resize() {
            // Reset the legacy drawing buffer once, including any old 2D pixels.
            if(canvas && alive) { canvas.width=1; canvas.height=1; }
        }
        function setScene(id) {
            if(alive && valid(id)) { current=id; backdropOwner=owner; root.CatTwin?.setScene(id); }
            return current;
        }
        resize();
        setScene(current);
        return {
            BACKDROPS,setScene,resize,
            current:()=>alive ? root.CatTwin?.scene?.() ?? current : current,
            destroy() {
                alive=false;
                if(backdropOwner===owner) {
                    backdropOwner=null;
                    root.CatTwin?.setScene(null);
                }
            }
        };
    }
    root.TwinScenes=Object.freeze({createRenderer,valid});
    root.TwinBackdrop=Object.freeze({BACKDROPS,createBackdrop});
})(typeof globalThis!=='undefined'?globalThis:this);
