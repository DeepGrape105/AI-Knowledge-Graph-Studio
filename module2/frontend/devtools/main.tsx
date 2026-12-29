import React, {useState} from 'react'
import {createRoot} from 'react-dom/client'
import {DeveloperCenter} from './DeveloperCenter'
import {studioApi,unlock} from './studioApi'
import './home.css'
function App(){
 const [graphs,setGraphs]=useState<{id:string;title:string}[]>()
 const [id,open]=useState('')
 const [error,setError]=useState('')
 return <main className="home"><small>LOCALHOST　 /　 DEVELOPER TOOLS</small><h1>本机开发者诊断</h1>
 {graphs?<><p>选择要检查的测试图谱</p>{graphs.map(g=><button key={g.id} onClick={()=>open(g.id)}>{g.title}　→</button>)}
 <button className="lock" onClick={()=>{unlock('');setGraphs(undefined);open('')}}>锁定工具</button></>:
 <form onSubmit={async e=>{e.preventDefault();const form=e.currentTarget;unlock(String(new FormData(form).get('key')));form.reset()
 try{setGraphs(await studioApi('/api/graphs'));setError('')}catch{unlock('');setError('访问失败，请检查本机服务和访问码。')}}}>
 <p>仅供开发测试，使用本机 Docker 生成的独立访问码。</p>
 <input type="password" required autoComplete="off" name="key" aria-label="开发者访问码" placeholder="开发者访问码"/><button>解锁诊断工具</button>
 {error&&<p role="alert">{error}</p>}</form>}
 {id&&<DeveloperCenter base={'/api/studio/graphs/'+id} close={()=>open('')}/>}</main>
}
createRoot(document.getElementById('root')!).render(<App/>)
