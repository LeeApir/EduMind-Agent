// Every preview is drawn locally from the sample lesson. No live classroom is loaded.
const paths = {
  home:'M3 10 12 3l9 7v10a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1Z',
  panel:'M5 4h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM9 4v16m7-11-3 3 3 3',
  book:'M12 6Q8 3 2 5v14q6-2 10 1 4-3 10-1V5q-6-2-10 1v14',
  pen:'M5 3h13q2 0 2 2v14q0 2-2 2H5V3Zm-2 5h4m-4 8h4m4-7 5 5m-5 0 5-5',
  path:'M3 3h6v6H3zM15 15h6v6h-6zM9 6h7q5 0 5 3t-5 3H8q-5 0-5 3t5 3h7',
  chart:'M3 20h18M5 15v-4m7 4V4m7 11V8',
  target:'M22 12a10 10 0 1 1-10-10M17 12a5 5 0 1 1-5-5m0 5 6-6m0 0V3l3-2v3h3l-3 2Z',
  settings:'m10 2-.6 2.4-2 .9-2.2-1.1L2.5 9l1.9 1.5v3L2.5 15l2.7 4.8 2.2-1.1 2 .9L10 22h4l.6-2.4 2-.9 2.2 1.1 2.7-4.8-1.9-1.5v-3L21.5 9l-2.7-4.8-2.2 1.1-2-.9L14 2ZM15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 0 1 7 0',
  clock:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 6v6l4 2',
  plus:'M12 5v14M5 12h14', up:'M12 20V4m-7 7 7-7 7 7',
  down:'m6 9 6 6 6-6', back:'M20 12H4m7-7-7 7 7 7',
  search:'M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0ZM16 16l5 5',
  folder:'M2 7q0-3 3-3h4l3 3h7q3 0 3 3v8q0 2-2 2H4q-2 0-2-2Z',
  addfolder:'M2 7q0-3 3-3h4l3 3h7q3 0 3 3v8q0 2-2 2H4q-2 0-2-2ZM9 13.5h6m-3-3v6',
  trash:'M3 6h18M9 6V3h6v3M5 6l1 13q0 2 2 2h8q2 0 2-2l1-13m-9 4v7m4-7v7',
  edit:'m4 15 12-12q1-1 2 0l3 3q1 1 0 2L9 20l-6 1Zm10-10 5 5',
  restore:'M3 4v6h6m-6 0a9 9 0 1 1 1 7',
  close:'M5 5l14 14M5 19 19 5', check:'m4 12 5 5L20 6',
  bulb:'M9 18c0-4-4-4-4-9a7 7 0 1 1 14 0c0 5-4 5-4 9zm1 3h4',
  sort:'M4 6h16M4 12h11M4 18h6',
  dots:'M5 12h.1M12 12h.1M19 12h.1',
  arrow:'M4 12h16m-7-7 7 7-7 7',
  grid:'M3 3h7v7H3zm11 0h7v7h-7zM3 14h7v7H3zm11 0h7v7h-7z',
  refresh:'M20 11a8 8 0 0 0-15-3L3 11m0-6v6h6m12 2-2 3a8 8 0 0 1-15-3m17 6v-6h-6',
}
function icon(name, size=20) {
  return `<svg aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="${name==='dots'?3.3:1.75}"><path d="${paths[name]}"/></svg>`
}
function markPages(){
  return `<path fill="#253db7" d="M1 13q15 1 27 13 12-12 27-13v25Q39 39 28 49 17 39 1 38Z"/><path fill="#4869f1" d="M5 7q14 3 23 13v24Q18 35 5 34Z"/><path fill="#749bff" d="M9 1q12 4 19 14v19Q21 24 9 21Z"/><path fill="#527bfa" d="M28 29q9-12 23-15v19q-12 1-23 11Z"/><path fill="#3955db" d="M39 0C41 9 42 10 50 12 42 14 41 15 39 24 37 15 36 14 28 12 36 10 37 9 39 0Z"/>`
}
function mark(){return `<svg aria-hidden="true" viewBox="0 0 56 52" class="mark">${markPages()}</svg>`}
const logo=mark()+'<b>Edu<span>Mind</span></b>'
const palette = [
  ['#2c64ca','#e6efff','#a4c9ff'],['#a8542c','#fff0db','#ffc982'],
  ['#11796c','#e2f7f0','#78dac1'],['#6541b3','#f0eaff','#c2a9ff'],
  ['#ae436d','#ffe9f3','#f7adc4'],['#255286','#e1f4fe','#7dc1ef']
]
const swatches = {
 蓝色:'#68acf9',紫色:'#a080f7',薄荷绿:'#45c5a6',橙色:'#f79e50',
 玫红:'#f273a4',湖蓝:'#33bcd5',金黄:'#edb633',岩灰:'#8695af'
}
const symbols = {
 tree:'知识结构',cap:'学业',folder:'文件夹',book:'阅读',code:'编程',formula:'数学',
 globe:'语言',music:'音乐',flask:'实验',star:'收藏',target:'目标',bulb:'灵感'
}
Object.assign(paths,{
 tree:'M9 2h6v5H9zM12 7v5m-7 4v-4h14v4M2 16h6v6H2zm14 0h6v6h-6z',
 cap:'m1 9 11-6 11 6-11 6Zm4 2v6q7 6 14 0v-6m3-1v7',
 code:'m7 7-5 5 5 5m10-10 5 5-5 5M14 4l-4 16',
 formula:'M19 7V4H5l8 8-8 8h14v-3',
 globe:'M22 12A10 10 0 1 1 2 12a10 10 0 0 1 20 0ZM2 12h20M12 2q-9 10 0 20 9-10 0-20Z',
 music:'M9 18V5l12-3v13M9 9l12-3M9 18a3.5 3 0 1 1-7 0 3.5 3 0 1 1 7 0Zm12-3a3.5 3 0 1 1-7 0 3.5 3 0 1 1 7 0Z',
 flask:'M8 3h8m-6 0v7l-6 9q-1 2 2 2h12q3 0 2-2l-6-9V3M7 15h10',
 star:'M12 2l3 6 7 1-5 5 1 7-6-3-6 3 1-7-5-5 7-1Z',
 user:'M16 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM4 21a8 6 0 0 1 16 0',
})
function appearance(f) {
 // Preserve earlier sample folders that only stored a palette index.
 const tone=/^#[0-9a-f]{6}$/i.test(f.tone)?f.tone:Object.values(swatches)[f.color%5]||swatches.蓝色
 const symbol=Object.hasOwn(symbols,f.symbol)||f.symbol==='none'?f.symbol:['tree','cap'][f.color]||'folder'
 return {tone,symbol}
}
function folderArt(f,count) {
  const {tone,symbol}=appearance(f)
  const [r,g,b]=tone.slice(1).match(/../g).map(v=>parseInt(v,16))
  const light=r*.299+g*.587+b*.114>194
  const tint=amount=>'rgb('+[r,g,b].map(x=>Math.round(x*(1-Math.abs(amount))+255*Math.max(0,amount))).join(',')+')'
  const key='f'+f.id
  return `<svg class="folder-art" viewBox="0 0 320 180" aria-hidden="true">
    <defs>
      <linearGradient id="${key}" x2=".25" y2="1"><stop stop-color="${tint(0.45)}"/><stop offset="1" stop-color="${tint(0)}"/></linearGradient>
      <linearGradient id="${key}b" x2="1" y2=".6"><stop stop-color="${tint(-0.04)}"/><stop offset="1" stop-color="${tint(-0.23)}"/></linearGradient>
    </defs>
    <path d="M3 24Q3 6 21 6H105C123 6 126 24 142 24H299Q317 24 317 42V155H3Z" fill="url(#${key}b)"/>
    ${count?`<g class="sheets"><rect x="26" y="28" width="266" height="105" rx="10" fill="${tint(0.72)}" transform="rotate(-4 160 60)"/>
      <rect x="17" y="37" width="285" height="106" rx="10" fill="#fff" transform="rotate(1 160 60)"/></g>`:''}
    <path class="flap" d="M1 67Q0 50 17 50H105C123 50 123 64 140 64H303Q320 64 319 81L312 156Q311 174 293 174H27Q9 174 8 156Z" fill="url(#${key})" stroke="#ffffff80" stroke-width="1.5"/>
    <path stroke="#ffffffb0" stroke-width="3" stroke-linecap="round" d="M29 72h44"/>
    ${symbol==='none'?'':`<path transform="translate(252 114) scale(1.86)" d="${paths[symbol]}" fill="none" stroke="${light?'#403a46':'white'}" stroke-width="1.55" stroke-linecap="round" stroke-linejoin="round" opacity="${light ? .65 : .88}"/>`}
    </svg>`
}
const wave = (v,i)=> Array.from({length:51},(_,j)=>{
 const h=7+Math.abs(Math.sin(j/5)*Math.cos(j/11))*(56+i*3)
 return `<path d="M${j*11} ${v-h}v${2*h}" opacity="${.5+Math.abs(Math.cos(j/9))*.45}"/>`
}).join('')
function drawing(type,ink,soft,mid){
 const range=n=>Array.from({length:n},(_,i)=>i)
 switch(type){
 case 'memory':
  return ['进程 A','进程 B','空闲','进程 C'].map((s,i)=>`<rect x="${i*137}" y="21" width="126" height="91" rx="9" fill="${i===2?'none':'white'}" stroke="${mid}" stroke-width="2.5" stroke-dasharray="${i===2?'7 6':'none'}"/><text x="${i*137+63}" y="75" font-size="23" text-anchor="middle">${s}</text>`).join('')

 case 'music':
  return `<g stroke="${ink}" stroke-width="5" stroke-linecap="round">${wave(79,0)}</g>`
 case 'process':
  return [0,1].map(i=>`<g transform="translate(${i*283} 0)"><rect x="0" y="10" width="246" height="126" fill="white" stroke="${mid}" stroke-width="3" rx="12"/><rect x="14" y="22" rx="6" width="218" height="33" fill="${soft}"/><text x="123" y="45" font-size="20" text-anchor="middle">进程 ${i?'B':'A'}</text>${range(i+2).map(j=>`<path d="M${37+j*68} 105q13-58 24-18t22-6" fill="none" stroke="${ink}" stroke-width="5" stroke-linecap="round"/>`).join('')}</g>`).join('')
 case 'search':
  return range(7).map(i=>`<rect x="${i*76}" y="39" width="68" height="68" rx="9" fill="${i===3?ink:'white'}"/><text fill="${i===3?'white':ink}" font-size="26" x="${i*76+34}" y="82" text-anchor="middle">${[2,5,8,12,16,19,24][i]}</text>`).join('')+'<path d="M262 32l-10-15h20Z"/><text x="243" y="139" font-size="20">mid</text>'
 case 'nodes':
  return range(3).map(i=>`<g transform="translate(${i*187} 18)"><rect y="12" width="136" height="86" fill="white" rx="11" stroke="${mid}" stroke-width="3"/><path d="M87 12v86" stroke="${mid}" stroke-width="3"/><text x="43" y="67" font-size="34" text-anchor="middle">${[7,4,2][i]}</text>${i===2?'<path d="M105 40l15 30m0-30-15 30" stroke="currentColor" stroke-width="4"/>':'<circle cx="111" cy="55" r="6"/><path d="M111 55h63m-12-10 12 10-12 10" fill="none" stroke="currentColor" stroke-width="4"/>'}</g>`).join('')
 case 'plot':
  return `<path d="M10 85H528M80 0v150" stroke="${mid}" stroke-width="3"/><path d="M12 136Q70 140 115 85T225 30T335 85T445 136T534 85" stroke="${ink}" stroke-width="6" fill="none"/><circle cx="335" cy="85" r="10"/>`
 case 'matrix':
  return [['Allocation','1   0   2'],['Max','3   2   2'],['Need','2   2   0']].map(([name,num],i)=>`<g transform="translate(${i*185} 17)"><rect width="165" height="114" fill="white" rx="10"/><text x="82" y="37" font-size="21" text-anchor="middle">${name}</text><text x="82" y="85" font-family="monospace" font-size="27" text-anchor="middle" xml:space="preserve">${num}</text></g>`).join('')
 case 'stack':
  return range(4).map(i=>`<g transform="translate(${i*138} 0)">${range(i===3?2:i+1).map(j=>`<rect x="8" y="${104-43*j}" width="98" height="38" rx="6" fill="${j===2?ink:'white'}"/><text x="58" y="${131-43*j}" text-anchor="middle" font-size="22" fill="${j===2?'white':ink}">${[3,6,9][j]}</text>`).join('')}</g>`).join('')
 default:
  return `<path d="M64 78h398M266 78l110-51M266 78l110 50" fill="none" stroke="${mid}" stroke-width="6"/>${[54,160,266,376,376,482].map((x,j)=>`<circle cx="${x}" cy="${j===3?27:j===4?128:78}" r="26" stroke="${ink}" stroke-width="4" fill="${j===2?ink:'#fff'}"/>`).join('')}`
 }
}
function titleCover(c) {
 const letters=Array.from(c.name.trim())
 const lines=[letters.slice(0,11).join('')]
 if(letters.length>11)lines.push(letters.slice(11,letters.length>22?21:22).join('')+(letters.length>22?'…':''))
 return `<svg class="slide default-cover" viewBox="0 0 640 360" aria-hidden="true" style="background:linear-gradient(115deg,#eff5ff,#e2ebff 65%,#dce5ff)">
  <g transform="translate(42 38) scale(.68)">${markPages()}</g>
  <text x="92" y="65" font-size="28" fill="#3c579f" font-weight="650" letter-spacing="-.6">EduMind</text>
  ${lines.map((s,i)=>`<text x="41" y="${lines.length===1?178:146+i*58}" fill="#213c80" font-size="48" font-weight="700">${esc(s)}</text>`).join('')}
  <path fill="#c2d6ff" d="M0 304Q170 246 357 304Q463 233 640 209V360H0Z"/>
  <path fill="#a7c3ff" d="M0 279Q171 245 357 327Q466 259 640 245V360H0Z"/>
  <path fill="#83a9ff" d="M0 310Q150 278 357 341Q472 282 640 283V360H0Z"/>
  <path fill="none" stroke="white" stroke-width="2" opacity=".85" d="M0 289Q190 262 357 334Q471 271 640 261"/>
  <path fill="#7499f5" d="M535 159Q539 185 565 189Q539 193 535 219Q531 193 505 189Q531 185 535 159Z" transform="translate(21 -108) scale(.98)"/>
 </svg>`
}
function cover(c) {
 if(!c.made || !c.type)return titleCover(c)
 const [ink,soft,mid]=palette[c.color%6]
 const title=c.slide || c.original
 return `<svg class="slide" aria-hidden="true" viewBox="0 0 640 360" style="color:${ink};background:${soft}" fill="currentColor">
 <circle r="182" cx="603" cy="10" fill="${mid}" opacity=".17"/><circle r="143" cx="605" cy="10" stroke="white" stroke-width="2" fill="none" opacity=".7"/>
 <rect x="46" y="46" width="32" height="5" rx="2"/><text x="90" y="55" font-weight="600" font-size="20" letter-spacing="2">${esc(c.subject)}</text>
 <text x="43" y="121" font-weight="700" font-size="${Math.min(45,506/Math.min(14,Array.from(title).length))}">${esc(Array.from(title).slice(0,14).join(''))}</text>
 <g transform="translate(49 158)">${drawing(c.type,ink,soft,mid)}</g>
 </svg>`
}
