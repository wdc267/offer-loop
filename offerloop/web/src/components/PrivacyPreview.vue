<script setup lang="ts">
import {computed,ref,watch} from 'vue'
const props=defineProps<{payload:Record<string,unknown>}>()
const preview=ref<Record<string,unknown>>()
const error=ref('')
const busy=ref(false)
let revision=0
const fieldLabels:Record<string,string>={fact:'经历',jd:'岗位 JD',role:'目标岗位',references:'参考片段',question:'当前问题',answer:'当前回答'}
const known=Object.keys(fieldLabels)
watch(()=>props.payload,()=>{close()}, {deep:true})
const sections=computed(()=>{
  const value=preview.value
  if(!value)return []
  return known.filter(key=>key in value).map(key=>({key,label:fieldLabels[key],value:value[key]}))
})
const extra=computed(()=>{
  const value=preview.value
  if(!value)return ''
  const rest=Object.fromEntries(Object.entries(value).filter(([key])=>!known.includes(key)))
  return Object.keys(rest).length?JSON.stringify(rest,null,2):''
})
function isEmpty(value:unknown){return value===null||value===undefined||(typeof value==='string'&&!value.trim())||(Array.isArray(value)&&!value.length)}
function text(value:unknown){return typeof value==='string'?value:JSON.stringify(value,null,2)}
function referenceTitle(item:any,index:number){return item?.name||item?.source||item?.title||item?.id||'参考片段 '+(index+1)}
async function load(){
  const current=revision
  busy.value=true
  error.value=''
  try {
    const response=await fetch('/api/privacy/preview',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(props.payload)})
    const result=await response.json()
    if(!response.ok)throw new Error(result.detail||'预览失败')
    if(current===revision)preview.value=result.payload
  } catch(e) {if(current===revision)error.value=(e as Error).message}
  finally {if(current===revision)busy.value=false}
}
function close(){
  revision++
  preview.value=undefined
  error.value=''
  busy.value=false
}
</script>
<template>
<div class="privacy-preview">
<div class="privacy-preview-actions">
<button type="button" class="secondary" :disabled="busy" @click="load">{{busy?'正在脱敏…':'预览脱敏内容'}}</button>
<button v-if="preview" type="button" class="secondary" @click="close">关闭预览</button>
</div>
<small>本地过滤姓名、联系方式、证件号码及标注地址。请检查特殊写法是否遗漏。</small>
<p v-if="error" role="alert">{{error}}</p>
<div v-if="preview" class="privacy-sections">
<section v-for="section in sections" :key="section.key">
<h3>{{section.label}}</h3>
<template v-if="section.key==='references'">
<template v-if="Array.isArray(section.value)&&section.value.length">
<article v-for="(item,index) in section.value" :key="index">
<b>{{referenceTitle(item,index)}}<template v-if="item?.version"> · 版本 {{String(item.version).slice(0,8)}}</template></b>
<pre class="resume-text">{{typeof item?.content==='string'?item.content:text(item)}}</pre>
</article>
</template>
<p v-else class="muted">暂无参考片段</p>
</template>
<p v-else-if="isEmpty(section.value)" class="muted">暂无</p>
<pre v-else class="resume-text">{{text(section.value)}}</pre>
</section>
<details v-if="extra"><summary>原始数据</summary><pre class="resume-text">{{extra}}</pre></details>
</div>
</div>
</template>
