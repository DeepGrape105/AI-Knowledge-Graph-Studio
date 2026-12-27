import { BookOpen, Lightbulb, FileText, Sparkles } from 'lucide-react';

export function Brand() {
  return <div className="kn-brand"><img src="/knote.svg" alt="" width="34" height="34" />Knote</div>;
}

export function StudioArt() {
  return <svg className="kn-art" viewBox="0 0 440 262" fill="none" aria-hidden="true">
    <defs>
      <linearGradient id="leaf" x2=".8" y2="1"><stop stopColor="#60d6b7"/><stop offset="1" stopColor="#047567"/></linearGradient>
      <linearGradient id="page" x2=".5" y2="1"><stop stopColor="#fff"/><stop offset="1" stopColor="#cefae9"/></linearGradient>
      <path id="tile" d="M144 142Q135 137 144 132L211 96Q220 91 229 96L296 132Q305 137 296 142L229 178Q220 183 211 178Z"/>
    </defs>
    <g stroke="#7bbcae" strokeWidth="1.6" strokeDasharray="5 5">
      <path d="M220 137H129Q107 137 107 115V85Q107 62 84 62H57M220 137H335Q358 137 358 114V75M220 158H143Q121 158 121 180V201H77M220 158H306Q323 158 323 175V194Q323 211 342 211H383"/>
      <ellipse cx="220" cy="148" rx="128" ry="83" opacity=".45"/>
    </g>
    <g fill="#5dbca3" stroke="#fff" strokeWidth="3">
      <circle cx="107" cy="113" r="6"/><circle cx="323" cy="184" r="6"/><circle cx="273" cy="73" r="5"/><circle cx="151" cy="218" r="5"/>
    </g>
    <g style={{filter:'drop-shadow(0 12px 9px #096b5526)'}}>
      <use href="#tile" y="36" fill="#076e60"/><use href="#tile" y="29" fill="url(#leaf)"/>
      <use href="#tile" y="17" fill="#56bca2"/><use href="#tile" y="12" fill="#adf2db" stroke="#fff"/>
      <use href="#tile" fill="#84dabe"/><use href="#tile" y="-6" fill="url(#page)" stroke="#fff" strokeWidth="2"/>
      <ellipse cx="220" cy="131" rx="26" ry="10" fill="#86d7b8" opacity=".55"/>
      <path d="M220 132Q225 101 203 82M220 115Q224 91 246 75" stroke="#087965" strokeWidth="5" strokeLinecap="round"/>
      <path d="M215 99Q163 101 164 53Q216 53 215 99M228 91Q219 33 284 27Q283 91 228 91" fill="url(#leaf)"/>
      <path d="M213 97L181 70M229 91L265 49" stroke="#c7f6cb" strokeWidth="2.5" strokeLinecap="round"/>
    </g>
    {([[56,62,BookOpen,'#117d70'],[358,67,Lightbulb,'#db901e'],[74,202,FileText,'#5989d8'],[383,211,Sparkles,'#886bd3']] as const).map(([x,y,Icon,color]) =>
      <g key={x} transform={`translate(${x},${y})`}>
        <rect x="-25" y="-25" width="50" height="50" rx="15" fill="white" stroke="#dcebe6" style={{filter:'drop-shadow(0 5px 5px #21544a14)'}}/>
        <Icon x="-12" y="-12" color={color} strokeWidth="1.8"/>
      </g>)}
    <path d="M137 31v14m-7-7h14M305 104v12m-6-6h12M187 232v10m-5-5h10" stroke="#efb856" strokeWidth="3" strokeLinecap="round"/>
  </svg>;
}
