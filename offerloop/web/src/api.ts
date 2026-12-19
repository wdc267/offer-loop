export async function request<T=any>(path:string,options?:RequestInit):Promise<T>{
  const response=await fetch('/api/'+path,options)
  const value=await response.json()
  if(!response.ok)throw new Error(typeof value.detail==='string'?value.detail:'请求失败，请检查输入')
  return value
}
export const json=(value:unknown,method='POST'):RequestInit=>({method,headers:{'Content-Type':'application/json'},body:JSON.stringify(value)})
