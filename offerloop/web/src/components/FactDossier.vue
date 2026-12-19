<script setup lang="ts">
import {ref,watch,onBeforeUnmount} from 'vue'
import {request,json} from '../api'
const newId=()=>crypto.randomUUID()
const props=defineProps<{resumeId:string,resumeRevision:number}>()
const emit=defineEmits<{saved:[]}>()
type Record={id:string,kind:string,title:string,text:string,source_section:number|null,organization?:string|null,role?:string|null,start_date?:string|null,end_date?:string|null,technologies?:string[]}
const dossier=ref<{revision:number,resume_revision:number,stale:boolean,records:Record[]}>(),error=ref(''),notice=ref(''),busy=ref(false),loadedId=ref('')
let generation=0
async function load(){
  const current=++generation,id=props.resumeId,revision=props.resumeRevision
  const active=()=>current===generation&&id===props.resumeId&&revision===props.resumeRevision
  dossier.value=undefined;loadedId.value='';busy.value=false
  error.value='';notice.value=''
  try{
    const loaded=await request('resumes/'+id+'/dossier')
    if(!active())return
    dossier.value=loaded;loadedId.value=id
  }catch(e){if(active())error.value=(e as Error).message}
}
watch(()=>[props.resumeId,props.resumeRevision],([id,rev])=>{
  if(dossier.value && id===loadedId.value && rev===dossier.value.resume_revision)return
  void load()
},{immediate:true,flush:'sync'})
onBeforeUnmount(()=>{generation++})
function setTechnologies(record:Record,value:string){
  record.technologies=value.split(/[、,，]/).map(item=>item.trim()).filter(Boolean).slice(0,40)
}
function addRecord(){
  if(!dossier.value)return
  error.value='';notice.value=''
  dossier.value.records.push({id:newId(),kind:'other',title:'新增经历',text:'',source_section:null,organization:null,role:null,start_date:null,end_date:null,technologies:[]})
}
function removeRecord(id:string){
  if(!dossier.value)return
  dossier.value.records=dossier.value.records.filter(record=>record.id!==id)
  error.value='';notice.value=''
}
async function save(){
  if(!dossier.value||busy.value||loadedId.value!==props.resumeId)return
  const current=generation,id=props.resumeId,revision=props.resumeRevision
  const active=()=>current===generation&&id===props.resumeId&&revision===props.resumeRevision
  error.value='';notice.value=''
  const records=dossier.value.records
  if(!records.length){error.value='至少保留一条档案记录。';return}
  const index=records.findIndex(record=>!record.title.trim()||!record.text.trim())
  if(index>=0){error.value='第 '+(index+1)+' 条记录需填写档案标题和档案内容。';return}
  busy.value=true
  try{
    const saved=await request('resumes/'+id+'/dossier',json({...dossier.value,records:records.map(record=>({...record,confirmed:true})),resume_revision:revision},'PUT'))
    if(!active())return
    dossier.value=saved
    notice.value='档案已保存并确认，全部内容将用于面试。'
    emit('saved')
  }catch(e){if(active())error.value=(e as Error).message}
  finally{if(active())busy.value=false}
}
</script>
<template>
<details class="fact-dossier">
  <summary>结构化经历档案</summary>
  <p>按教育、工作、项目和技能整理，已自动提取能明确识别的信息；未知字段留空，不自动补写公司、角色或数字。每条记录都可编辑或删除，点击“保存结构化档案”会一次确认全部记录，整份档案脱敏后用于面试。</p>
  <p v-if="error" role="alert">{{error}}</p>
  <p v-if="notice" role="status">{{notice}}</p>
  <template v-if="dossier">
    <p v-if="dossier.stale" role="alert">简历版本已变化，请核对后重新保存档案；旧档案暂不参与面试。</p>
    <details v-for="record in dossier.records" :key="record.id">
      <summary>{{record.title||'未命名记录'}} · {{record.text.length}} 字</summary>
      <label>档案类别<select v-model="record.kind"><option value="education">教育</option><option value="work">工作</option><option value="project">项目</option><option value="skills">技能</option><option value="other">其他</option></select></label>
      <label>档案标题<input v-model="record.title" maxlength="100"></label>
      <div class="form-grid">
        <label>学校 / 公司 / 项目组织<input v-model="record.organization" maxlength="150" placeholder="未识别可留空"></label>
        <label>专业 / 岗位 / 项目角色<input v-model="record.role" maxlength="100" placeholder="未识别可留空"></label>
        <label>开始时间<input v-model="record.start_date" maxlength="20" placeholder="未识别可留空"></label>
        <label>结束时间<input v-model="record.end_date" maxlength="20" placeholder="未识别可留空"></label>
      </div>
      <label>技术标签（用顿号或逗号分隔）<input :value="(record.technologies||[]).join('、')" maxlength="500" placeholder="未识别可留空" @input="setTechnologies(record,($event.target as HTMLInputElement).value)"></label>
      <label>档案内容<textarea v-model="record.text" maxlength="60000"></textarea></label>
      <small>{{record.source_section===null?'手动填写':'原文分段 '+(record.source_section+1)}}</small>
      <button type="button" class="text-button" :disabled="busy" @click="removeRecord(record.id)">删除此记录</button>
    </details>
    <div class="row-actions settings-actions">
      <button type="button" class="secondary" :disabled="busy" @click="addRecord">添加档案记录</button>
      <button type="button" :disabled="busy" @click="save">保存结构化档案</button>
    </div>
  </template>
</details>
</template>
