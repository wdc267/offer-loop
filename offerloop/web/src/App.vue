<script setup lang="ts">
import {computed, onMounted, onUnmounted, ref, watch} from 'vue'
import Voice from './components/Voice.vue'
import PrivacyPreview from './components/PrivacyPreview.vue'
import ResumeRating from './components/ResumeRating.vue'
import CoreEvaluation from './components/CoreEvaluation.vue'
import FactDossier from './components/FactDossier.vue'
const practiceMode=ref<'jd'|'general'>('jd')
const preparation=ref<any>()
async function previewPreparation(){await handle(async()=>{preparation.value=await api('preparation',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({fact:fact.value,jd:jd.value,role:role.value,confirmed:confirmed.value,documents:selected.value,practice_mode:practiceMode.value})})})}
import KnowledgeManager from './components/KnowledgeManager.vue'
import SourceReview from './components/SourceReview.vue'
import AccountLogin from './components/AccountLogin.vue'
import {localStore,sessionStore} from './accountStorage'
const authRequired=ref(false),multiUser=ref(false)
const reloadAfterLogin=()=>location.reload()
async function logout(){await fetch('/api/auth/logout',{method:'POST'});location.reload()}

type Entry = {question:string,answer:string}
type Assessment = {status:string,quote?:string,feedback?:string,variant?:string,verdict?:string,score?:number|null}
type Resume = {id:string,name?:string,filename:string,revision:number,confirmed:boolean,fact:string,text:string,sections:{title:string,text:string}[]}
type ResumeInfo=Pick<Resume,'id'|'name'|'filename'|'revision'|'confirmed'>
type Target={id:string,name:string,jd:string,revision:number}
type RoleProfile={key:string,id:string|null,name:string,jd:string,revision:number,focus:string}
const roleProfiles=ref<RoleProfile[]>([])
const templateKey=ref('')
const roleSearch=ref('')
const rolePage=ref(1)
const expandedRoleJd=ref('')
const roleDialog=ref<HTMLDialogElement>()
const roleSnapshot=ref({role:'',jd:'',id:'',revision:0,key:''})
const roleChoices=computed(()=>[...roleProfiles.value,...targets.value.filter(t=>!roleProfiles.value.some(p=>p.id===t.id)).map(t=>({...t,key:''}))])
const allRoles=computed(()=>roleChoices.value.filter(t=>(t.name+' '+t.jd).toLowerCase().includes(roleSearch.value.toLowerCase())))
const rolePages=computed(()=>Math.max(1,Math.ceil(allRoles.value.length/6)))
function roleOptionValue(item:{key?:string,id:string|null}){
  return item.key?'profile:'+item.key:'target:'+item.id
}
function jdSections(jd:string){
  return Array.from(new Set((jd.match(/【[^】]+】/g)||[]).map(item=>item.slice(1,-1))))
}
function toggleRoleJd(item:RoleProfile|Target){
  const value=roleOptionValue(item)
  expandedRoleJd.value=expandedRoleJd.value===value?'':value
}
function chooseRole(item:{key?:string,id:string|null,name:string,jd:string,revision:number}){
  templateKey.value=item.key||''
  targetId.value=item.id||''
  targetRevision.value=item.revision
  role.value=item.name
  jd.value=item.jd
  targetNotice.value=''
  if(item.id)localStore.setItem('offerloop.target',item.id)
  else localStore.removeItem('offerloop.target')
}
watch(roleSearch,()=>rolePage.value=1)
function openRole(item?:RoleProfile|Target){
  roleSnapshot.value={role:role.value,jd:jd.value,id:targetId.value,revision:targetRevision.value,key:templateKey.value}
  if(item && 'key' in item && item.key)editTemplate(item as RoleProfile)
  else if(item)selectTarget(item.id!)
  else newTarget()
  roleDialog.value?.showModal()
}
function cancelRole(){
  const previous=roleSnapshot.value
  role.value=previous.role;jd.value=previous.jd;targetId.value=previous.id;targetRevision.value=previous.revision;templateKey.value=previous.key
  if(previous.id)localStore.setItem('offerloop.target',previous.id)
  else localStore.removeItem('offerloop.target')
  roleDialog.value?.close()
}
const resumeSearch=ref('')
const resumePage=ref(1)
const filteredResumes=computed(()=>resumes.value.filter(r=>(r.name||r.filename).toLowerCase().includes(resumeSearch.value.toLowerCase())))
const resumePages=computed(()=>Math.max(1,Math.ceil(filteredResumes.value.length/5)))
watch(resumeSearch,()=>resumePage.value=1)
const libraryPage=ref(1)
const filteredDocuments=computed(()=>documents.value.filter(d=>d.name.toLowerCase().includes(search.value.toLowerCase())))
const libraryPages=computed(()=>Math.max(1,Math.ceil(filteredDocuments.value.length/8)))
async function deleteRole(item:{name:string,id:string|null,key?:string}){
  if(!window.confirm('确认删除岗位“'+item.name+'”？历史面试及分析记录会保留。'))return
  await handle(async()=>{
    const path=item.key?'role-profiles/'+encodeURIComponent(item.key):'targets/'+item.id
    await api(path,{method:'DELETE'})
    if((item.id && targetId.value===item.id)||templateKey.value===item.key||(!targetId.value&&role.value===item.name))newTarget()
    targets.value=await api<Target[]>('targets')
    roleProfiles.value=await api<RoleProfile[]>('role-profiles')
    targetNotice.value='岗位已删除。'
  })
}
function editTemplate(item:RoleProfile){
  templateKey.value=item.key
  targetId.value=item.id||''
  targetRevision.value=item.revision
  role.value=item.name
  jd.value=item.jd
  targetNotice.value='正在编辑 '+item.name
  document.getElementById('role-editor')?.scrollIntoView({behavior:'smooth',block:'start'})
}
type State = {
  role:string,
  sources?:string[],
  id:string, revision:number, phase:string, question:string, history:Entry[], notice:string, mode:string,
  summary?:{score:number|null,assessed_main:number,answered_main:number,pending:number,complete:boolean},
  report?:Assessment[], references?:{source:string, version:string, content:string}[],
  practice?:Partial<Entry> & {original:number,result?:Assessment}
}
const state = ref<State>()
const mode = ref('')
const fact = ref('')
const jd = ref('')
const confirmed = ref(false)
const answer = ref('')
const busy = ref(false)
const error = ref('')
const resume = ref<Resume>()
const uploading = ref(false)
const MAX_FACT = 20000
const resumeNotice = ref('')
const selectedResumeId=ref('')
const resumeVersions=ref<Resume[]>([])
const resumes=ref<ResumeInfo[]>([])
const resumeName=ref('')
const targets=ref<Target[]>([])
const targetId=ref(localStore.getItem('offerloop.target')||'')
const targetRevision=ref(0)
const targetNotice=ref('')
const previewPayload=computed(()=>({fact:fact.value,_preview_documents:selected.value,_preview_query:jd.value}))
const analysisPreviewPayload=computed(()=>({fact:fact.value}))
const resumePreviewPayload=computed(()=>({fact:fact.value}))
async function refreshResumes(){
  resumes.value=await api<ResumeInfo[]>('resumes')
}
async function selectResume(id:string){
  if(id===resume.value?.id)return true
  if(resume.value && (resume.value.fact!==fact.value || resume.value.confirmed!==confirmed.value) && !window.confirm('当前编辑尚未确认保存。切换简历将使用目标简历的已保存内容，是否继续？'))return false
  let loaded=false
  await handle(async()=>{
    const result=await resumeRequest('/'+id)
    resume.value=result
    resumeName.value=result.name||result.filename
    resumeVersions.value=[]
    fact.value=result.fact
    confirmed.value=result.confirmed
    resumeNotice.value=result.confirmed?'经历已确认，可开始面试。':'请核对并保存结构化档案以确认经历。'
    localStore.setItem('offerloop.resume',id)
    selectedResumeId.value=id
    loaded=true
  })
  return loaded
}
async function editSelectedResume(){
  if(!selectedResumeId.value)return
  if(await selectResume(selectedResumeId.value))navigate('resume-import')
}
async function chooseResume(item:ResumeInfo){
  if(busy.value||uploading.value)return
  await selectResume(item.id)
}
type OriginalPreview={item:ResumeInfo,kind:'image'|'pdf'|'text'|'download',url:string,text?:string}
const originalDialog=ref<HTMLDialogElement>()
const originalPreview=ref<OriginalPreview>()
const originalLoading=ref(false)
const originalError=ref('')
function originalKind(filename:string):OriginalPreview['kind']{
  const ext=filename.toLowerCase().split('.').pop()||''
  if(['png','jpg','jpeg'].includes(ext))return 'image'
  if(ext==='pdf')return 'pdf'
  if(['txt','md'].includes(ext))return 'text'
  return 'download'
}
function clearOriginalPreview(){
  if(originalPreview.value?.url)URL.revokeObjectURL(originalPreview.value.url)
  originalPreview.value=undefined
}
function closeOriginal(){
  originalDialog.value?.close()
}
async function viewOriginal(item:ResumeInfo){
  if(originalLoading.value)return
  originalError.value=''
  clearOriginalPreview()
  originalDialog.value?.showModal()
  originalLoading.value=true
  try{
    const response=await fetch('/api/resumes/'+item.id+'/original')
    if(!response.ok){
      const body=await response.json().catch(()=>({}))
      throw new Error(typeof body.detail==='string'?body.detail:'原始文件不可用')
    }
    const blob=await response.blob()
    const kind=originalKind(item.filename)
    if(kind==='text'){
      originalPreview.value={item,kind,url:'',text:await blob.text()}
    }else{
      originalPreview.value={item,kind,url:URL.createObjectURL(blob)}
    }
  }catch(e){
    originalError.value=(e as Error).message
  }finally{
    originalLoading.value=false
  }
}
async function renameResume(){
  const current=resume.value
  if(!current)return
  await handle(async()=>{
    resume.value=await resumeRequest('/'+current.id,{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:resumeName.value})})
    await refreshResumes()
  })
}
async function deleteResume(item:ResumeInfo){
  if(!window.confirm('确认删除 '+(item.name||item.filename)+' 及其确认历史？已有面试记录会保留。'))return
  await handle(async()=>{
    await resumeRequest('/'+item.id,{method:'DELETE'})
    if(selectedResumeId.value===item.id)selectedResumeId.value=''
    if(resume.value?.id===item.id)manual()
    await refreshResumes()
  })
}
function selectTarget(id:string){
  templateKey.value=''
  const target=targets.value.find(t=>t.id===id)
  if(!target)return
  targetId.value=target.id
  targetRevision.value=target.revision
  role.value=target.name
  jd.value=target.jd
  targetNotice.value=''
  localStore.setItem('offerloop.target',target.id)
}
function newTarget(){
  templateKey.value=''
  targetId.value=''
  localStore.removeItem('offerloop.target')
  role.value=''
  jd.value=''
  targetNotice.value=''
}
async function sourceUpdated(approved:any){
  await handle(async()=>{
    targets.value=await api<Target[]>('targets')
    roleProfiles.value=await api<RoleProfile[]>('role-profiles')
    const profile=roleProfiles.value.find(p=>p.id===approved?.target_id)
    if(profile){
      templateKey.value=profile.key
      targetId.value=profile.id||''
      targetRevision.value=profile.revision
      role.value=profile.name
      jd.value=profile.jd
      if(profile.id)localStore.setItem('offerloop.target',profile.id)
    }else if(approved?.target_id){
      selectTarget(approved.target_id)
    }
  })
}
async function saveTarget(){
  await handle(async()=>{
    const path=templateKey.value?'role-profiles/'+encodeURIComponent(templateKey.value):'targets'+(targetId.value?'/'+targetId.value:'')
    const target=await api<Target>(path,{method:templateKey.value||targetId.value?'PUT':'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:role.value,jd:jd.value,revision:targetRevision.value})})
    targetId.value=target.id
    targetRevision.value=target.revision
    localStore.setItem('offerloop.target',target.id)
    targets.value=await api<Target[]>('targets')
    roleProfiles.value=await api<RoleProfile[]>('role-profiles')
    targetNotice.value='岗位与 JD 已保存。'
    roleSearch.value=''
    rolePage.value=Math.floor(allRoles.value.findIndex(item=>item.id===target.id)/6)+1
    roleDialog.value?.close()
  })
}
async function loadVersions(){
  if(resume.value) resumeVersions.value=await api<Resume[]>('resumes/'+resume.value.id+'/versions')
}
const storedRole=localStore.getItem('offerloop.role')
const role=ref(!storedRole||storedRole==='AI 应用开发实习生'?'AI 应用开发':storedRole)
const selectedRoleChoice=computed({
  get(){
    if(templateKey.value)return 'profile:'+templateKey.value
    if(targetId.value){
      const profile=roleProfiles.value.find(p=>p.id===targetId.value)
      return profile?'profile:'+profile.key:'target:'+targetId.value
    }
    const match=roleChoices.value.find(item=>item.name===role.value)
    return match?roleOptionValue(match):''
  },
  set(value:string){
    const item=roleChoices.value.find(choice=>roleOptionValue(choice)===value)
    if(item)chooseRole(item)
  }
})
type DocumentInfo={id:string,name:string,chars:number,version:string}
type Improvement={title?:string,issue?:string,evidence?:string,action?:string,original?:string,rewrite?:string,category?:string,kind?:string,mode?:'rewrite'|'supplement'|'strategy',rule?:string,priority?:'high'|'medium'|'low'}
type RewriteClause={rewritten_quote:string,original_index:number,original?:{quote:string}}
type Analysis={id:string,role:string,fact:string,jd:string,matched:string[],weak:string[],missing:string[],duties:string[],required:string[],bonus:string[],coverage?:number|null,summary?:string,strengths?:string[],created_at?:string,rewrite:string,method:string,rewrite_source?:{clauses?:RewriteClause[]},rating?:{version:string,method:string,scope:string,total:number|null,dimensions:{key:string,name:string,max:number,score:number|null,evidence:{criterion:string,quote:string}[],gaps:string[]}[]},improvements?:Improvement[],evidence:Record<string,string[]>}
const documents=ref<DocumentInfo[]>([])
const selected=ref<string[]>([])
const search=ref('')
watch(search,()=>libraryPage.value=1)
watch(rolePages,value=>rolePage.value=Math.min(rolePage.value,value))
watch(resumePages,value=>resumePage.value=Math.min(resumePage.value,value))
watch(libraryPages,value=>libraryPage.value=Math.min(libraryPage.value,value))
const analysis=ref<Analysis>()
const currentAnalysis=computed(()=>analysis.value?.role===role.value && analysis.value?.jd===jd.value && [analysis.value.fact,analysis.value.rewrite].includes(fact.value) ? analysis.value : undefined)
const improvementLabels:Record<'high'|'medium'|'low',string>={high:'高优先级',medium:'中优先级',low:'低优先级'}
const priorityShort:Record<'high'|'medium'|'low',string>={high:'高',medium:'中',low:'低'}
function improvementPriority(item:Improvement):'high'|'medium'|'low'{
  if(item.priority==='high'||item.priority==='medium'||item.priority==='low')return item.priority
  if(item.kind==='missing')return 'high'
  if(item.kind==='weak')return 'medium'
  return 'low'
}
function improvementTitle(item:Improvement){
  return item.issue||item.title||'改进建议'
}
function improvementCategory(item:Improvement){
  if(item.category)return item.category
  if(item.kind==='missing'||item.kind==='weak')return '技能'
  if(item.kind==='verification')return '内容'
  return '表达'
}
function categoryClass(category:string){
  return ({项目:'cat-project',技能:'cat-skill',内容:'cat-content',表达:'cat-expression'} as Record<string,string>)[category]||'cat-other'
}
function improvementMode(item:Improvement){
  if(item.mode==='strategy'||item.kind==='strategy'||item.kind==='bonus')return '投递策略参考'
  if(item.mode==='supplement'||item.kind==='missing')return '需补充真实经历'
  if(item.mode==='rewrite'||item.original||item.rewrite)return '可直接改写'
  return ''
}
const groupedImprovements=computed(()=>{
  const items=(currentAnalysis.value?.improvements||[]).slice(0,10)
  return (['high','medium','low'] as const)
    .map(key=>({key,label:improvementLabels[key],items:items.filter(item=>improvementPriority(item)===key)}))
    .filter(group=>group.items.length)
})
function splitClauses(value:string){
  return Array.from(value.matchAll(/[^。；;\n]+/g)).map(match=>match[0].trim()).filter(Boolean)
}
type CompareOriginal={quote:string,originalIndex:number,newIndex:number}
type CompareRewritten={quote:string,index:number,originalIndex:number,changed:boolean}
const comparison=computed(()=>{
  const value=currentAnalysis.value
  if(!value)return {original:[] as CompareOriginal[],rewritten:[] as CompareRewritten[],changed:false}
  const clauses=value.rewrite_source?.clauses||[]
  if(clauses.length){
    const changedClauses=clauses.map((clause,index)=>{
      const originalQuote=clause.original?.quote||clause.rewritten_quote
      const originalIndex=clause.original_index??index
      return {
        quote:clause.rewritten_quote,
        index,
        originalIndex,
        originalQuote,
        changed:originalIndex!==index||originalQuote!==clause.rewritten_quote
      }
    }).filter(item=>item.changed)
    const original=changedClauses
      .slice()
      .sort((a,b)=>a.originalIndex-b.originalIndex)
      .map(item=>({quote:item.originalQuote,originalIndex:item.originalIndex,newIndex:item.index}))
    const rewritten=changedClauses.map(item=>({quote:item.quote,index:item.index,originalIndex:item.originalIndex,changed:item.changed}))
    return {original,rewritten,changed:changedClauses.length>0}
  }
  const originalQuotes=splitClauses(value.fact)
  const rewrittenQuotes=splitClauses(value.rewrite)
  const hasProvenance=originalQuotes.length===rewrittenQuotes.length
  if(hasProvenance){
    const original:CompareOriginal[]=[]
    const rewritten:CompareRewritten[]=[]
    rewrittenQuotes.forEach((quote,index)=>{
      if(quote===originalQuotes[index])return
      original.push({quote:originalQuotes[index],originalIndex:index,newIndex:index})
      rewritten.push({quote,index,originalIndex:index,changed:true})
    })
    return {original,rewritten,changed:rewritten.length>0}
  }
  const original=originalQuotes
    .map((quote,index)=>({quote,originalIndex:index,newIndex:index}))
    .filter(item=>rewrittenQuotes[item.originalIndex]!==item.quote)
  const rewritten=rewrittenQuotes
    .map((quote,index)=>({quote,index,originalIndex:index,changed:true}))
    .filter(item=>originalQuotes[item.index]!==item.quote)
  return {original,rewritten,changed:original.length>0||rewritten.length>0}
})
watch(()=>[fact.value,jd.value,role.value,practiceMode.value,selected.value.join(',')],()=>{preparation.value=undefined})
watch(role,value=>localStore.setItem('offerloop.role',value))
async function api<T>(path:string,options?:RequestInit):Promise<T>{
  const response=await fetch('/api/'+path,options)
  const result=await response.json()
  if(!response.ok) throw new Error(typeof result.detail==='string'?result.detail:'请求失败，请检查输入')
  return result
}
async function updateLibrary(){
  documents.value=await api<DocumentInfo[]>('documents')
  selected.value=selected.value.filter(id=>documents.value.some(d=>d.id===id))
}
async function handle(action:()=>Promise<void>){
  error.value=''
  busy.value=true
  try{await action()}catch(e){error.value=(e as Error).message}finally{busy.value=false}
}
async function uploadDocuments(event:Event){
  const input=event.target as HTMLInputElement
  const files=Array.from(input.files||[])
  input.value=''
  if(files.length>10){error.value='每次最多上传 10 份资料';return}
  await handle(async()=>{
    const failures:string[]=[]
    for(const file of files){
      try{
        if(file.size>10*1024*1024)throw new Error('资料超过 10 MiB（10,485,760 字节）')
        await api('documents?filename='+encodeURIComponent(file.name),{method:'POST',body:file})
      }
      catch(e){failures.push(file.name+' · '+(e as Error).message)}
    }
    await updateLibrary()
    error.value=failures.join('，')
  })
}
function removeDocument(doc:DocumentInfo){
  if(window.confirm('确认删除 '+doc.name+'？历史资料引用将失效。')){
    void handle(async()=>{await api('documents/'+doc.id,{method:'DELETE'});await updateLibrary()
      if(state.value)await refresh(state.value.id)})
  }
}
async function analyze(){
  await handle(async()=>{
    analysis.value=await api<Analysis>('analysis',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({fact:fact.value,jd:jd.value,role:role.value,confirmed:confirmed.value,resume_id:resume.value?.id,resume_revision:resume.value?.revision})})
    localStore.setItem('offerloop.analysis.'+mode.value,analysis.value.id)
  })
}
async function changeAnalysisResume(event:Event){
  const select=event.target as HTMLSelectElement
  if(!select.value)return
  if(!await selectResume(select.value))select.value=resume.value?.id||''
}
const pages = [
  {id:'resumes',label:'简历库',group:'求职准备',ready:true,description:''},
  {id:'resume-import',label:'简历导入',group:'求职准备',ready:true,description:''},
  {id:'analysis',label:'简历分析',group:'求职准备',ready:true,description:''},
  {id:'roles',label:'岗位与信息源',group:'求职准备',ready:true,description:''},
  {id:'knowledge',label:'知识库',group:'求职准备',ready:true,description:''},
  {id:'prepare',label:'面试准备',group:'面试训练',ready:true,description:''},
  {id:'live',label:'模拟面试',group:'面试训练',ready:true,description:''},
  {id:'report',label:'报告与复练',group:'面试训练',ready:true,description:''},
]
const view = ref('resumes')
const menuOpen = ref(false)
const collapsedGroups = ref<Record<string,boolean>>({})
const currentPage = computed(()=>pages.find(page=>page.id===view.value))
type Preferences = {nickname:string,school:string,major:string,graduation:string,direction:string,font:'normal'|'large',historyOpen:boolean}
const profile = ref<Preferences>({nickname:'',school:'',major:'',graduation:'',direction:'',font:'normal',historyOpen:false})
const savedProfile = ref({...profile.value})
const profileNotice = ref('')
const profileError = ref('')
const routePaths:Record<string,string> = {resumes:'/resumes','resume-import':'/resumes/import',analysis:'/jobs/analysis',roles:'/roles',knowledge:'/knowledge',prepare:'/interviews/new',live:'/interviews/live',report:'/interviews/report',profile:'/profile'}
function navigate(page:string) {
  window.location.hash = routePaths[page] || '/resumes'
  view.value = page
  menuOpen.value = false
}
function restoreRoute() {
  const matched=Object.keys(routePaths).find(key=>routePaths[key]===window.location.hash.slice(1))
  view.value = matched || 'resumes'
  if(!matched)history.replaceState(null,'','#/resumes')
  menuOpen.value = false
}
function saveProfile() {
  profileError.value = ''
  profileNotice.value = ''
  try {
    localStore.setItem('offerloop.profile',JSON.stringify(profile.value))
    savedProfile.value = {...profile.value}
    profileNotice.value = '资料与设置已保存到当前浏览器。'
  } catch {profileError.value = '浏览器未能保存，请检查存储设置后重试。'}
}
watch(()=>state.value?.phase,phase=>{
  if (view.value==='live' && (phase==='report' || phase==='done')) navigate('report')
})
watch(jd,value=>{localStore.setItem('offerloop.jd',value);targetNotice.value=''})
watch(role,()=>{targetNotice.value=''})
const waiting = computed(() => ['preparing','deciding','scoring','review'].includes(state.value?.phase || ''))
const canPractice = computed(() => state.value?.report?.some(r => ['live','demo'].includes(r.status) && r.verdict !== '达标'))
const phaseLabels:Record<string,string> = {preparing:'正在准备题目', deciding:'回答已保存，正在准备下一步', scoring:'正在逐题评估',review:'复答已保存，正在评估'}
let timer:number | undefined

async function request(path:string, body?:unknown):Promise<State> {
  const response = await fetch('/api/sessions' + path, body === undefined ? {} : {
    method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
  if (!response.ok) throw new Error(response.status === 409 ? '状态已经更新，请刷新后查看。' : '请求未完成，请检查输入或稍后重试。')
  return response.json()
}
async function refresh(id:string) {
  try {
    const latest = await request('/'+id)
    if (id === localStore.getItem('offerloop.session.'+mode.value) && (!state.value || latest.revision >= state.value.revision)) state.value = latest
    error.value = ''
  } catch (e) { error.value = (e as Error).message }
}
onMounted(async () => {
  const identity=await fetch('/api/auth/me').then(r=>r.json()).catch(()=>({authenticated:true,multi_user:false}))
  multiUser.value=identity.multi_user
  if(identity.multi_user&&!identity.authenticated){authRequired.value=true;return}
  restoreRoute()
  window.addEventListener('hashchange',restoreRoute)
  try {
    jd.value = localStore.getItem('offerloop.jd') || sessionStore.getItem('offerloop.jd') || ''
    const stored = JSON.parse(localStore.getItem('offerloop.profile') || 'null')
    if (stored && typeof stored==='object') {
      for (const key of ['nickname','school','major','graduation','direction'] as const) {
        if (typeof stored[key]==='string' || typeof stored[key]==='number') profile.value[key] = String(stored[key]).slice(0,120)
      }
      profile.value.font = stored.font==='large' ? 'large' : 'normal'
      profile.value.historyOpen = stored.historyOpen===true
      savedProfile.value = {...profile.value}
    }
  } catch {profileError.value = '已保存资料无法读取，可以重新填写保存。'}
  try {
    mode.value = (await (await fetch('/api/mode')).json()).mode
  } catch { error.value = '无法确认模型模式，请刷新页面。'; return }
  const resumeId = localStore.getItem('offerloop.resume')
  if (resumeId) {
    try {
      resume.value = await resumeRequest('/'+resumeId)
      resumeName.value=resume.value.name||resume.value.filename
      selectedResumeId.value=resume.value.id
      fact.value = resume.value.fact
      confirmed.value = resume.value.confirmed
      if (confirmed.value) resumeNotice.value = '经历已确认，可开始面试。'
    } catch(e) {error.value = (e as Error).message}
  }
  const id = localStore.getItem('offerloop.session.'+mode.value)
  if (id) await refresh(id)
  try{
    roleProfiles.value=await api<RoleProfile[]>('role-profiles')
    await refreshResumes()
    targets.value=await api<Target[]>('targets')
    const savedTarget=targets.value.find(t=>t.id===targetId.value)
    if(savedTarget)targetRevision.value=savedTarget.revision
    await updateLibrary()
    const aid=localStore.getItem('offerloop.analysis.'+mode.value)
    if(aid){
      analysis.value=await api<Analysis>('analysis/'+aid)
      if(!resume.value&&!fact.value&&analysis.value.role===role.value&&analysis.value.jd===jd.value){
        fact.value=analysis.value.fact
        confirmed.value=true
      }
    }
  }catch(e){error.value=(e as Error).message}
  timer = window.setInterval(() => {if (waiting.value && state.value) void refresh(state.value.id)}, 400)
})
onUnmounted(()=>{clearInterval(timer);window.removeEventListener('hashchange',restoreRoute);clearOriginalPreview()})
async function act(action:()=>Promise<State>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    state.value = await action()
    localStore.setItem('offerloop.session.'+mode.value,state.value.id)
    answer.value = ''
  } catch(e) {error.value = (e as Error).message}
  finally {busy.value = false}
}
function submit() {
  const current = state.value!
  const storageKey = 'offerloop.pending.'+current.id
  let draft:any = null
  try {
    draft = JSON.parse(sessionStore.getItem(storageKey) || 'null')
  } catch {
    draft = null
    sessionStore.removeItem(storageKey)
  }
  const retry = draft?.revision === current.revision && draft.answer === answer.value
  const body = retry ? draft : {revision:current.revision,key:crypto.randomUUID(),answer:answer.value}
  sessionStore.setItem(storageKey,JSON.stringify(body))
  void act(async () => {
    const result = await request('/'+current.id+'/answers',body)
    sessionStore.removeItem(storageKey)
    return result
  })
}
function transition(action:string) {
  const s = state.value!
  void act(async()=>{
    const result = await request('/'+s.id+'/'+action,{revision:s.revision})
    navigate('live')
    return result
  })
}
function newInterview() {
  localStore.removeItem('offerloop.session.'+mode.value)
  state.value = undefined
  answer.value = ''
  confirmed.value = false
  error.value = ''
  navigate('prepare')
}
async function resumeRequest(path:string, init?:RequestInit):Promise<Resume> {
  const response = await fetch('/api/resumes'+path,init)
  if (!response.ok) {
    const body = await response.json().catch(()=>({}))
    throw new Error(typeof body.detail === 'string' ? body.detail : '简历请求未完成，请重试或手动粘贴经历。')
  }
  return response.json()
}
async function upload(event:Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  uploading.value = true
  error.value = ''
  try {
    if (file.size > 2*1024*1024) throw new Error('文件不能超过 2 MiB，可以手动粘贴经历。')
    resume.value = await resumeRequest('?filename='+encodeURIComponent(file.name),{method:'POST',body:file})
    resumeName.value=resume.value.name||resume.value.filename
    await refreshResumes()
    selectedResumeId.value=resume.value.id
    resumeVersions.value=[]
    localStore.setItem('offerloop.resume',resume.value.id)
    fact.value = ''
    confirmed.value = false
    resumeNotice.value = '请核对并保存结构化档案，确认后即可开始面试。'
  } catch(e) {error.value = (e as Error).message}
  finally {uploading.value = false; input.value = ''}
}
function editFact() {
  confirmed.value = false
  resumeNotice.value = ''
}
async function dossierSaved(){
  if(!resume.value)return
  error.value=''
  try{
    const result=await resumeRequest('/'+resume.value.id)
    resume.value=result
    resumeName.value=result.name||result.filename
    fact.value=result.fact
    confirmed.value=result.confirmed
    resumeNotice.value='经历已确认，可开始面试。'
    await refreshResumes()
    await loadVersions()
  }catch(e){error.value=(e as Error).message}
}
async function startInterview() {
  if (state.value) {navigate('live');return}
  const body={practice_mode:practiceMode.value,fact:fact.value,jd:practiceMode.value==='general'?'':jd.value,confirmed:confirmed.value,role:role.value,documents:selected.value,analysis_id:practiceMode.value==='general'?undefined:currentAnalysis.value?.id,
    ...(resume.value ? {resume_id:resume.value.id,resume_revision:resume.value.revision} : {})}
  const signature=JSON.stringify(body)
  let pending: {signature:string,key:string}|undefined
  try{pending=JSON.parse(sessionStore.getItem('offerloop.pending-start')||'null')}catch{pending=undefined}
  const key=pending?.signature===signature?pending.key:crypto.randomUUID()
  sessionStore.setItem('offerloop.pending-start',JSON.stringify({signature,key}))
  await act(()=>request('',{...body,start_key:key}))
  if(state.value)sessionStore.removeItem('offerloop.pending-start')
  if (state.value) navigate('live')
}
function manual() {
  resumeName.value=''
  resumeVersions.value=[]
  localStore.removeItem('offerloop.resume')
  resume.value = undefined
  fact.value = ''
  editFact()
}
</script>
<template>
<AccountLogin v-if="authRequired" @authenticated="reloadAfterLogin"/><div v-else class="application" :class="{'large-text':savedProfile.font==='large'}">
<header class="app-header">
<a class="brand" href="#/resumes" aria-label="OfferLoop 简历库">Offer<span>Loop</span></a>
<div class="header-actions"><span class="mode-label">{{mode==='live'?'真实模型':mode==='demo'?'离线演示':'连接中'}}</span><a class="profile-link" href="#/profile"><span class="avatar" aria-hidden="true">{{savedProfile.nickname.slice(0,1)||'我'}}</span>个人中心</a><button v-if="multiUser" class="text-button" @click="logout">退出登录</button></div>
</header>
<div class="app-shell">
<button class="menu-toggle secondary" type="button" :aria-expanded="menuOpen" aria-controls="main-navigation" @click="menuOpen=!menuOpen">{{menuOpen?'收起导航':'展开导航'}}</button>
<aside id="main-navigation" class="sidebar" :class="{'is-open':menuOpen}">
<nav aria-label="主导航">
<div v-for="(group,index) in ['求职准备','面试训练']" :key="group" class="nav-group">
<button class="nav-heading" type="button" :aria-expanded="!collapsedGroups[group]" :aria-controls="'nav-group-'+index" @click="collapsedGroups[group]=!collapsedGroups[group]">
<span>{{group}}</span><span class="nav-chevron" :class="{'is-collapsed':collapsedGroups[group]}" aria-hidden="true">⌄</span>
</button>
<div :id="'nav-group-'+index" v-show="!collapsedGroups[group]">
<a v-for="page in pages.filter(p=>p.group===group)" :key="page.id" :href="'#'+routePaths[page.id]" :class="{'nav-active':view===page.id}" :aria-current="view===page.id?'page':undefined">
<span>{{page.label}}</span><small v-if="!page.ready" class="pending-badge">未实现</small>
</a></div></div></nav>
<div class="sidebar-footer"><small>目标岗位</small><p>{{role}}</p></div>
</aside>
<main class="workspace">
<div class="page-heading"><span>{{view==='profile'?'个人中心':currentPage?.label}}</span><small v-if="state && ['live','report'].includes(view)">已答 {{state.history.length}} 轮</small></div>
<p v-if="error" class="alert" role="alert">{{error}}</p>

<section v-if="view==='roles'" class="panel">
<div class="section-heading"><div><h1>岗位与信息源</h1><p class="muted">管理目标岗位，选择后用于简历分析和面试练习。</p></div><button @click="openRole()">新建岗位</button></div>
<div class="list-toolbar"><label>搜索岗位<input v-model="roleSearch" placeholder="搜索岗位名称或 JD"></label><small>共 {{allRoles.length}} 个岗位</small></div>
<p v-if="targetNotice" role="status">{{targetNotice}}</p>
<div class="role-grid">
<article v-for="item in allRoles.slice((rolePage-1)*6,rolePage*6)" :key="item.key||item.id!" class="role-card" :class="{'current-role':selectedRoleChoice===roleOptionValue(item)}" tabindex="0" title="点击切换当前岗位" @click="chooseRole(item)" @keydown.enter.prevent="chooseRole(item)" @keydown.space.prevent="chooseRole(item)">
<div class="section-heading"><h3>{{item.name}}</h3><small v-if="selectedRoleChoice===roleOptionValue(item)" class="status-chip">当前岗位</small></div>
<p class="role-jd-preview" :class="{expanded:expandedRoleJd===roleOptionValue(item)}">{{item.jd||'尚未填写岗位 JD'}}</p>
<div v-if="item.jd" class="role-jd-meta"><div class="role-tags"><span v-for="tag in jdSections(item.jd)" :key="tag">{{tag}}</span></div><button type="button" class="text-button role-jd-toggle" @click.stop="toggleRoleJd(item)" @keydown.enter.stop @keydown.space.stop>{{expandedRoleJd===roleOptionValue(item)?'收起 JD':'查看完整 JD'}}</button></div>
<div class="row-actions"><button class="secondary" :aria-label="'编辑岗位 '+item.name" @click.stop="openRole(item)">编辑岗位</button><button class="text-button" :disabled="busy" :aria-label="'删除岗位 '+item.name" @click.stop="deleteRole(item)">删除</button></div>
</article></div>
<p v-if="!allRoles.length" class="empty-state">没有匹配的岗位，可调整搜索或新建岗位。</p>
<div class="pagination"><small>第 {{rolePage}} / {{rolePages}} 页</small><button class="secondary" :disabled="rolePage===1" @click="rolePage--">上一页</button><button class="secondary" :disabled="rolePage===rolePages" @click="rolePage++">下一页</button></div>
<small>岗位配置按版本冻结，已开始的面试保留原快照。</small><SourceReview :role="role" :target-id="targetId" :revision="targetRevision" :template-key="templateKey" @updated="sourceUpdated"/>
<dialog ref="roleDialog" class="editor-dialog" aria-labelledby="role-dialog-title" @cancel.prevent="cancelRole">
<form @submit.prevent="saveTarget"><div class="section-heading"><h2 id="role-dialog-title">{{targetId||templateKey?'编辑岗位':'新建岗位'}}</h2><button type="button" class="text-button" :disabled="busy" @click="cancelRole">取消</button></div>
<label id="role-editor">目标岗位<input v-model.trim="role" maxlength="80" required placeholder="输入自定义岗位"></label>
<label>岗位 JD<textarea v-model.trim="jd" maxlength="2000" rows="9" placeholder="填写或修改岗位职责与要求"></textarea></label>
<p v-if="error" role="alert">{{error}}</p><button :disabled="busy||!role.trim()">保存岗位与 JD</button></form></dialog>
</section>
<section v-else-if="view==='analysis'" class="panel">
<h1>简历分析</h1><p class="muted">结合已确认的简历经历与目标 JD，找出缺少的证据和可以改善的表达。</p><section class="analysis-inputs">
<div class="form-grid">
<label>目标岗位<select v-model="selectedRoleChoice"><option v-if="!selectedRoleChoice" value="" disabled>请选择岗位</option><option v-for="item in roleChoices" :key="roleOptionValue(item)" :value="roleOptionValue(item)">{{item.name}}</option></select></label>
<label>简历经历<select :value="resume?.id||''" :disabled="busy||uploading" @change="changeAnalysisResume"><option value="" disabled>{{resumes.length?'请选择简历':'暂无简历，请先导入'}}</option><option v-for="item in resumes" :key="item.id" :value="item.id">{{item.name||item.filename}}</option></select></label>
</div>
<label>岗位 JD<textarea v-model.trim="jd" maxlength="2000"></textarea></label>
<p v-if="mode==='live'">分析前会过滤识别到的个人信息，再将经历与 JD 发往 DeepSeek 并产生费用。</p>
<PrivacyPreview :payload="analysisPreviewPayload"/>
<button :disabled="!role||!confirmed||!fact||!jd||busy" @click="analyze">{{busy?'分析中…':'分析简历'}}</button></section>
<article v-if="currentAnalysis"><div class="analysis-overview">
<CoreEvaluation :summary="currentAnalysis.summary" :strengths="currentAnalysis.strengths" :total="currentAnalysis.rating?.total??null" :created-at="currentAnalysis.created_at"/>
<ResumeRating v-if="currentAnalysis.rating" :rating="currentAnalysis.rating"/><p v-else class="muted legacy-rating">旧分析没有维度评分，请重新分析生成。</p>
</div>
<h2>简历不足与改善建议</h2>
<p v-if="!groupedImprovements.length">当前样本未生成额外建议，可补充更多真实项目细节后再次分析。</p>
<div v-for="group in groupedImprovements" :key="group.key" class="improvement-group" :class="'group-'+group.key">
<h3><span class="priority-badge" :class="'priority-'+group.key">{{group.label}}</span><span class="improvement-count">{{group.items.length}} 条</span><span class="improvement-divider" aria-hidden="true"></span></h3>
<details v-for="(item,i) in group.items" :key="i" class="improvement-item">
<summary><span class="priority-badge" :class="'priority-'+group.key">{{priorityShort[group.key]}}</span><span class="category-badge" :class="categoryClass(improvementCategory(item))">{{improvementCategory(item)}}</span><span v-if="improvementMode(item)" class="mode-badge">{{improvementMode(item)}}</span><span class="improvement-title">{{improvementTitle(item)}}</span></summary>
<div class="advice-body">
<div v-if="item.original||item.rewrite" class="advice-compare">
<div class="advice-original"><span class="advice-label">原文</span><p>{{item.original||'暂无对应原句，请结合真实经历补充。'}}</p></div>
<div class="advice-rewrite"><span class="advice-label">如何改写</span><p>{{item.rewrite||item.action||'请根据真实经历补充具体改写。'}}</p></div>
</div>
<blockquote v-else-if="item.evidence">{{item.evidence}}</blockquote>
<p v-if="item.action && (!item.original || item.rewrite)" class="advice-action">{{item.action}}</p>
</div>
</details></div>
<details v-if="comparison.changed" class="rewrite-compare"><summary>查看原文与调整后的表达</summary>
<p class="muted">仅展示调整过的内容，未改写或新增原句内容。</p>
<div class="compare-grid">
<section><h3>原文</h3><ul class="compare-list"><li v-for="item in comparison.original" :key="item.originalIndex"><span class="compare-position">原第 {{item.originalIndex+1}} 点 → 新第 {{item.newIndex+1}} 点</span>{{item.quote}}</li></ul></section>
<section><h3>调整后的表达</h3><ul class="compare-list"><li v-for="item in comparison.rewritten" :key="item.index" class="moved"><span class="compare-position">原第 {{item.originalIndex+1}} 点 → 新第 {{item.index+1}} 点</span>{{item.quote}}</li></ul></section>
</div>
<button v-if="fact!==currentAnalysis.rewrite && !resume" class="secondary" @click="fact=currentAnalysis.rewrite;editFact();navigate('resume-import')">选用并重新确认</button>
</details><a class="button-link" href="#/interviews/new">带入面试</a></article>
</section>
<KnowledgeManager v-else-if="view==='knowledge'" v-model="selected" @updated="updateLibrary"/>

<section v-else-if="currentPage && !currentPage.ready" class="panel empty-state">
<span class="pending-badge">未实现</span><h1>{{currentPage.label}}</h1><p>此功能尚未实现。</p><p>{{currentPage.description}}</p><a class="button-link" href="#/resumes">返回简历库</a>
</section>

<section v-else-if="view==='profile'" class="panel">
<h1>个人中心</h1><p class="muted">个人资料与显示设置保存在当前浏览器，模型服务由平台统一提供。</p>
<form @submit.prevent="saveProfile">
<h2>个人资料</h2>
<div class="form-grid">
<label>昵称<input v-model.trim="profile.nickname" maxlength="40" autocomplete="nickname"></label>
<label>学校<input v-model.trim="profile.school" maxlength="120" autocomplete="organization"></label>
<label>专业<input v-model.trim="profile.major" maxlength="120"></label>
<label>毕业年份<input v-model="profile.graduation" type="number" min="2000" max="2100" step="1" placeholder="2027"></label>
<label class="full-width">求职方向<input v-model.trim="profile.direction" maxlength="120" placeholder="例如 AI 应用开发、后端开发"></label>
</div>
<h2 class="settings-title">使用设置</h2>
<label for="font-size">字号</label><select id="font-size" v-model="profile.font"><option value="normal">标准</option><option value="large">大号</option></select>
<label class="check"><input type="checkbox" v-model="profile.historyOpen">默认展开历史问答</label>
<p v-if="profileNotice" role="status">{{profileNotice}}</p><p v-if="profileError" role="alert">{{profileError}}</p>
<button>保存资料与设置</button>
</form>
</section>

<section v-else-if="view==='resumes'" class="panel resume-library">
<div class="section-heading"><div class="title-with-icon"><span class="resume-icon" aria-hidden="true"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M7 3h7l4 4v14H7z"/><path d="M14 3v4h4M10 12h6M10 16h6"/></svg></span><div><h1>简历库</h1><p class="muted">管理已保存的简历，点击切换当前使用简历，进入编辑并一键确认整份经历。</p></div></div><div class="row-actions"><button class="secondary" :disabled="busy||!selectedResumeId" @click="editSelectedResume">编辑选中简历</button><button @click="navigate('resume-import')">导入新简历</button></div></div>
<div class="list-toolbar"><label>搜索简历<input v-model="resumeSearch" placeholder="按简历名称搜索"></label><small>共 {{filteredResumes.length}} 份简历</small></div>
<div v-if="resumes.length" class="resume-list" aria-label="已上传简历">
<article v-for="item in filteredResumes.slice((resumePage-1)*5,resumePage*5)" :key="item.id" class="resume-row" :class="{'is-selected':selectedResumeId===item.id}" :aria-current="selectedResumeId===item.id?'true':undefined" tabindex="0" title="点击切换当前使用简历" @click="chooseResume(item)" @keydown.enter.prevent="chooseResume(item)" @keydown.space.prevent="chooseResume(item)">
<div class="resume-main"><span class="resume-icon" aria-hidden="true"><svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M7 3h7l4 4v14H7z"/><path d="M14 3v4h4M10 12h6M10 16h6"/></svg></span><div><b class="resume-title">{{item.name||item.filename}}</b></div></div>
<div class="row-actions"><button class="secondary" :disabled="originalLoading" :aria-label="'查看原文件 '+(item.name||item.filename)" @click.stop="viewOriginal(item)" @keydown.enter.stop @keydown.space.stop>查看原文件</button><button class="text-button" :disabled="busy||uploading" :aria-label="'删除简历 '+(item.name||item.filename)" @click.stop="deleteResume(item)">删除</button></div>
</article></div>
<p v-if="!filteredResumes.length" class="empty-state resume-empty"><span class="resume-icon large" aria-hidden="true"><svg viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M7 3h7l4 4v14H7z"/><path d="M14 3v4h4M10 12h6M10 16h6"/></svg></span><span>{{resumes.length?'没有匹配的简历，可调整搜索。':'还没有保存的简历，点击“导入新简历”开始。'}}</span></p>
<div v-if="resumes.length" class="pagination"><small>第 {{resumePage}} / {{resumePages}} 页</small><button class="secondary" :disabled="resumePage===1" @click="resumePage--">上一页</button><button class="secondary" :disabled="resumePage===resumePages" @click="resumePage++">下一页</button></div>
<dialog ref="originalDialog" class="editor-dialog original-dialog" aria-labelledby="original-dialog-title" @cancel.prevent="closeOriginal" @close="clearOriginalPreview">
<div class="section-heading"><h2 id="original-dialog-title">原文件预览 · {{originalPreview?.item.name||originalPreview?.item.filename||'加载中'}}</h2><button class="secondary" type="button" @click="closeOriginal">关闭</button></div>
<p v-if="originalLoading" role="status">正在加载原文件，请稍候。</p>
<p v-else-if="originalError" role="alert">{{originalError}}</p>
<template v-else-if="originalPreview">
<img v-if="originalPreview.kind==='image'" class="original-image" :src="originalPreview.url" :alt="'原文件预览 '+originalPreview.item.filename">
<iframe v-else-if="originalPreview.kind==='pdf'" class="original-frame" :src="originalPreview.url" :title="'原文件预览 '+originalPreview.item.filename"></iframe>
<pre v-else-if="originalPreview.kind==='text'" class="original-text">{{originalPreview.text}}</pre>
<p v-else class="muted">该格式暂不支持浏览器内预览，请下载后查看。</p>
<div class="original-actions"><a class="button-link secondary" :href="'/api/resumes/'+originalPreview.item.id+'/original?download=1'" :download="originalPreview.item.filename">下载原文件</a></div>
</template>
</dialog>
</section>
<section v-else-if="view==='resume-import'" class="panel">
<div class="section-heading"><div><h1>简历导入</h1><p class="muted">上传简历并提取原文，在结构化经历档案中编辑并一次保存确认整份经历。</p></div><a class="button-link secondary" href="#/resumes">返回简历库</a></div>
<div class="upload-area"><label>上传简历<input type="file" accept=".pdf,.docx,.md,.txt,.png,.jpg,.jpeg" :disabled="uploading || busy" @change="upload"></label>
<small>PDF、DOCX、MD、UTF-8 TXT、PNG、JPG，最大 2 MiB。PDF 最多 20 页，图片文字在本地识别。</small></div>
<p v-if="uploading" role="status">正在提取文字，请稍候。</p>
<p v-if="!resume" class="empty-state">尚未选择简历，可上传新简历，或到 <a href="#/resumes">简历库</a> 选择后点击“编辑选中简历”。</p>
<template v-if="resume">
<p class="filename">已提取 {{resume.filename}}</p>
<div class="resume-name"><label>简历名称<input v-model.trim="resumeName" maxlength="100" :disabled="busy||uploading"></label><button class="secondary" :disabled="busy||uploading||!resumeName" @click="renameResume">保存简历名称</button></div>
<FactDossier :resume-id="resume.id" :resume-revision="resume.revision" @saved="dossierSaved"/>
<p class="muted">在结构化经历档案中编辑并保存即完成确认；整份档案会在发送模型前脱敏。原始文件保存在本地。</p>
<details @toggle="loadVersions"><summary>查看确认历史</summary><article v-for="version in resumeVersions" :key="version.revision"><b>版本 {{version.revision}}</b><p>{{version.fact}}</p></article></details>
<details><summary>查看提取原文</summary><pre class="resume-text">{{resume.text}}</pre></details>
</template>
<template v-if="!resume">
<label>简历经历<textarea v-model.trim="fact" :disabled="uploading || busy" @input="editFact" :maxlength="MAX_FACT" placeholder="你负责了什么，做过哪些验证？"></textarea></label>
<label class="check"><input type="checkbox" v-model="confirmed" :disabled="uploading || busy">我已确认这段经历属实</label>
</template>
<p v-if="resumeNotice" role="status">{{resumeNotice}}</p>
<PrivacyPreview :payload="resumePreviewPayload"/>
</section>

<section v-else-if="view==='prepare'" class="panel">
<h1>准备这场面试</h1><p class="muted">{{role}} · <a href="#/roles">更改岗位</a> · <a href="#/knowledge">{{selected.length?'已选 '+selected.length+' 份资料':'使用内置资料'}}</a></p>
<template v-if="state"><p>当前已有一场面试，进度已保存。</p><a class="button-link" :href="['report','done'].includes(state.phase)?'#/interviews/report':'#/interviews/live'">查看当前面试</a>
<button v-if="['report','done'].includes(state.phase)" class="secondary" @click="newInterview">新建面试</button></template>
<template v-else>
<label>本次简历<select :value="resume?.id||''" :disabled="busy||uploading" @change="($event.target as HTMLSelectElement).value ? selectResume(($event.target as HTMLSelectElement).value) : manual()">
<option value="">手动填写经历</option><option v-for="item in resumes" :key="item.id" :value="item.id">{{item.name||item.filename}}</option>
</select></label>
<div class="fact-preview"><h2>本次使用的经历</h2><details><summary>{{fact?'查看完整经历 · '+fact.length+' 字':'请先确认或填写经历'}}</summary><p class="resume-text">{{fact||'请先在简历库里填写或选择一段经历。'}}</p></details><small>{{confirmed?'已确认':'待确认'}}</small><a href="#/resumes/import">编辑经历</a></div>
<form @submit.prevent="startInterview">
<label>训练方式<select aria-label="训练方式" v-model="practiceMode" @change="preparation=undefined"><option value="jd">岗位 JD 定向练习</option><option value="general">无 JD 通用练习</option></select></label>
<label v-if="practiceMode==='jd'">岗位 JD<textarea v-model.trim="jd" maxlength="2000" required placeholder="粘贴岗位职责或技能要求"></textarea></label><p v-else class="muted">根据岗位 Skill 与确认经历训练，不计算 JD 匹配分，也不使用此前分析。</p>
<button type="button" class="secondary" :disabled="!confirmed||!fact||busy" @click="previewPreparation">查看考点、来源与额度</button>
<div v-if="preparation" class="fact-preview"><h2>本次练习范围</h2><p>{{preparation.skill.topics.join('、')}} · Skill v{{preparation.skill.version}}</p><p>{{preparation.source_status}} · {{preparation.sources.length}} 个候选参考片段</p><p v-for="(source,i) in preparation.sources" :key="i">{{source.name}} · {{source.version.slice(0,8)}}</p><small>平台累计预算上限 {{preparation.budget.platform_total_limit_cny}} 元；工作区每日预留上限 {{preparation.budget.workspace_daily_reservation_limit_cny}} 元。{{preparation.notice}}</small></div>
<PrivacyPreview :payload="previewPayload"/>
<p class="model-notice">{{mode==='live'?'真实模型 · 个人信息过滤后，经历、岗位、参考资料和回答将发往 DeepSeek 并产生费用。':'离线演示 · 使用示例题和示例反馈。'}}</p>
<button :disabled="!mode || !role || busy || uploading || !confirmed || !fact || (practiceMode==='jd'&&!jd)">开始面试</button>
</form></template>
</section>

<section v-else-if="view==='live'" class="panel">
<template v-if="!state"><h1>还没有进行中的面试</h1><p>先确认经历并填写 JD，再开始练习。</p><a class="button-link" href="#/interviews/new">前往面试准备</a></template>
<template v-else>
<p v-if="state.notice" role="status">{{state.notice}}</p>
<template v-if="waiting"><h1>{{phaseLabels[state.phase]}}</h1><p>进度已保存，可以稍后继续。</p></template>
<template v-else-if="state.phase==='paused'"><h1>面试已暂停</h1><button @click="transition('resume')">继续作答</button></template>
<template v-else-if="['asking','practice'].includes(state.phase)">
<h1>{{state.phase==='practice'?'变式复练':'当前问题'}}</h1><blockquote>{{state.question}}</blockquote>
<Voice :key="state.id+state.revision" :question="state.question" :session-id="state.id" :revision="state.revision" @transcript="text=>answer=(answer+text).slice(0,2000)"/>
<form @submit.prevent="submit"><label>你的回答<textarea v-model="answer" required maxlength="2000"></textarea></label><button :disabled="busy || !answer.trim()">提交回答</button></form>
<PrivacyPreview :payload="{question:state.question,answer,_preview_session:state.id}"/>
<template v-if="state.phase==='asking'"><button class="secondary" :disabled="busy" @click="transition('skip')">跳过本题</button><button class="secondary" @click="transition('pause')">暂停面试</button><button v-if="state.history.length" class="secondary" @click="transition('finish')">结束并评分</button></template></template>
<template v-else><h1>这场面试已结束</h1><a class="button-link" href="#/interviews/report">查看反馈报告</a></template>
<details v-if="state.history.length" :open="savedProfile.historyOpen"><summary>已保存的问答</summary><article v-for="(entry,i) in state.history" :key="i"><b>{{entry.question}}</b><p>{{entry.answer}}</p></article></details>
</template>
</section>

<section v-else-if="view==='report'" class="panel">
<template v-if="!state || !['report','done'].includes(state.phase)"><h1>报告尚未生成</h1><p>{{state?'完成当前面试后查看逐题反馈和复练。':'开始一场面试后，这里会保存本次反馈。'}}</p><a class="button-link" :href="state?'#/interviews/live':'#/interviews/new'">{{state?'返回当前面试':'前往面试准备'}}</a></template>
<template v-else>
<h1>反馈报告</h1><p v-if="state.notice" role="status">{{state.notice}}</p>
<p>{{state.role}}</p><div v-if="state.summary" class="fact-preview"><h2>{{state.summary.score===null?'暂无有效总分':(state.summary.complete?'已答主问题得分':'部分主问题得分')+' '+state.summary.score+' / 100'}}</h2><p>有效评分 {{state.summary.assessed_main}} / 已答主问题 {{state.summary.answered_main}} · 待评回答 {{state.summary.pending}}</p><small>示例与待评不计零分，未考察技能不计入评价。</small></div><p>本场已评 {{state.report?.filter(item=>item.status!=='pending').length}} / {{state.history.length}} 轮</p>
<small v-if="state.mode==='demo'">离线示例反馈，仅用于演示流程。</small>
<article v-for="(row,i) in state.report" :key="i"><h3>{{state.history[i].question}}</h3>
<small>出题参考 · {{state.sources?.[i]}}</small>
<p v-if="row.status==='pending'">待评 · 回答已保存</p><p v-else-if="row.status==='skipped'">已跳过 · 不记零分，不生成能力结论</p><template v-else><small>{{row.status==='demo'?'示例反馈':row.verdict}}<span v-if="row.score!=null"> · {{row.score}} / 100</span></small><blockquote>{{row.quote}}</blockquote><p>{{row.feedback}}</p></template></article>
<details><summary>岗位参考资料</summary><p v-for="item in state.references" :key="item.source">{{item.source}} · {{item.version.slice(0,8)}}<br>{{item.content}}</p></details>
<button v-if="state.phase==='report' && canPractice" :disabled="busy" @click="transition('practice')">开始变式复练</button>
<button v-if="(state.phase==='report' && state.report?.some(r=>r.status==='pending')) || state.practice?.result?.status==='pending'" :disabled="busy" @click="transition('retry')">补评待评项</button>
<article v-if="state.practice?.result"><h2>复练记录</h2><small>原答</small><p>{{state.history[state.practice.original].answer}}</p><small>变式题</small><p>{{state.practice.question}}</p><small>复答</small><p>{{state.practice.answer}}</p><p>{{state.practice.result.status==='pending'?'待评':state.practice.result.feedback}}</p></article>
<button class="secondary" @click="newInterview">新建面试</button>
<details v-if="state.history.length" :open="savedProfile.historyOpen"><summary>已保存的问答</summary><article v-for="(entry,i) in state.history" :key="i"><b>{{entry.question}}</b><p>{{entry.answer}}</p></article></details>
</template>
</section>
</main></div></div>
</template>
