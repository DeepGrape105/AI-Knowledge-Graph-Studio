let credential = ''
export function unlock(value:string){ credential=value.trim() }
export async function studioApi<T>(url:string,opts:{signal?:AbortSignal}={}):Promise<T>{
 const r=await fetch(url,{...opts,credentials:'omit',cache:'no-store',redirect:'error',headers:{'X-Developer-Key':credential}})
 if(!r.ok)throw new Error(r.status===401?'访问码无效或已轮换，请重新获取。':'诊断请求失败 · '+r.status)
 return r.json()
}
