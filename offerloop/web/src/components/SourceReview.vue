<script setup lang="ts">
import {computed,onMounted,onUnmounted,ref} from 'vue'
import {request,json} from '../api'
const confirmChange=(text:string)=>window.confirm(text)
const props=defineProps<{role:string,targetId:string,revision:number,templateKey?:string}>()
const emit=defineEmits<{updated:[approved:any]}>()
const searchLinks=computed(()=>{
  const role=props.role.trim()
  if(!role)return []
  const query=encodeURIComponent(role)
  return [
    {label:'BOSS直聘',url:'https://www.zhipin.com/web/geek/job?query='+query},
    {label:'智联招聘',url:'https://sou.zhaopin.com/?kw='+query},
    {label:'牛客',url:'https://www.nowcoder.com/search?type=all&query='+query},
  ]
})
const content=ref(''),url=ref(''),permission=ref(false),error=ref(''),busy=ref(false),data=ref<any>({drafts:[],jobs:[]})
let timer:ReturnType<typeof setInterval>|undefined
async function refresh(){try{data.value=await request('sources')}catch(e){error.value=(e as Error).message}}
async function act(action:()=>Promise<void>){busy.value=true;error.value='';try{await action();await refresh()}catch(e){error.value=(e as Error).message}finally{busy.value=false}}
onMounted(()=>{void refresh();timer=setInterval(()=>{if(data.value.jobs.some((j:any)=>['queued','running'].includes(j.status)))void refresh()},2000)})
onUnmounted(()=>clearInterval(timer))
</script>
<template><details class="source-review"><summary>岗位信息来源与更新审核</summary><p class="muted">资料先生成草稿，经你审核后才更新岗位。发布时间未知时保留未知，旧面试不受影响。</p><div v-if="searchLinks.length" class="source-search-links"><span>搜索当前岗位：</span><a v-for="link in searchLinks" :key="link.label" :href="link.url" target="_blank" rel="noopener noreferrer">{{link.label}}</a></div><p class="source-boundary">以上入口仅跳转公开搜索页，应用不会自动抓取；请核对来源授权后将相关内容粘贴到下方导入。</p><p v-if="error" role="alert">{{error}}</p><label>来源 URL<input v-model.trim="url" maxlength="500" placeholder="可留空，或填写授权来源"></label><label>导入的岗位内容<textarea v-model.trim="content" maxlength="2000" placeholder="粘贴你有权使用的岗位要求"></textarea></label><label class="check"><input v-model="permission" type="checkbox">我已确认资料使用授权</label><div class="row-actions"><button :disabled="busy||!props.role||!content||!permission" @click="act(async()=>{await request('sources/import',json({role:props.role,content,source_url:url,permission}));content=''})">导入审核草稿</button><button class="secondary" :disabled="busy||!props.role||!url||!permission" @click="act(async()=>{await request('sources/collect',json({role:props.role,url}))})">采集许可来源</button></div><small>自动采集仅允许平台配置的域名；登录、验证码或网络受限时请使用手动导入。</small>
<article v-for="job in data.jobs" :key="job.id"><b>{{job.role}} · {{job.status}}</b><p>{{job.notice||job.url}}</p><button v-if="['queued','running'].includes(job.status)" class="text-button" @click="act(async()=>{await request('sources/jobs/'+job.id+'/cancel',{method:'POST'})})">取消采集</button></article>
<article v-for="draft in data.drafts" :key="draft.id"><h3>{{draft.role}} · {{draft.status}}</h3><small>来源发布时间：未知 · 版本 {{draft.source_version.slice(0,8)}}</small><p>{{draft.source_url||'手动导入'}}</p><pre class="resume-text">{{draft.content}}</pre><p v-if="props.targetId">启用后将替换当前岗位 JD，请先核对上方岗位及修订号。</p><button :disabled="busy||draft.status==='已启用'" @click="act(async()=>{if(!confirmChange('确认启用这份岗位草稿？仅影响后续新面试。'))return;const approved=await request('sources/'+draft.id+'/approve',json({target_id:props.targetId||null,revision:props.revision,template_key:props.templateKey||null}));emit('updated',approved)})">确认启用</button></article></details></template>
