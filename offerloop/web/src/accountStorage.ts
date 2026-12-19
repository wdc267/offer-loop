// Keep existing local drafts intact; each authenticated account has its own keys.
function scoped(storage:Storage){
  const key=(name:string)=>{
    const user=localStorage.getItem('offerloop.active-user')
    return user ? 'offerloop.user.'+user+'.'+name : name
  }
  return {getItem:(name:string)=>storage.getItem(key(name)),setItem:(name:string,value:string)=>storage.setItem(key(name),value),removeItem:(name:string)=>storage.removeItem(key(name))}
}
export const localStore=scoped(localStorage)
export const sessionStore=scoped(sessionStorage)
