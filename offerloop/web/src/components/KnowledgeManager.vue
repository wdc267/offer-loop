<script setup lang="ts">
import {computed,onMounted,ref} from 'vue'
import {request,json} from '../api'
type Doc={id:string,name:string,version:string,chars:number,collection_id?:string}
const selected=defineModel<string[]>({required:true})
const emit=defineEmits<{updated:[]}>()
const documents=ref<Doc[]>([]),collections=ref<{id:string,name:string,documents:number}[]>([]),trash=ref<Doc[]>([])
const search=ref(''),collection=ref(''),sort=ref<'recent'|'name'|'chars'>('recent'),newCollection=ref(''),error=ref(''),notice=ref(''),busy=ref(false),page=ref(1)
const versions=ref<{version:string,name:string,chars:number}[]>([]),versionDoc=ref<Doc>()
const filtered=computed(()=>{
  const query=search.value.trim().toLowerCase()
  const list=documents.value.filter(d=>d.name.toLowerCase().includes(query)&&(!collection.value||d.collection_id===collection.value))
  if(sort.value==='name')return [...list].sort((a,b)=>a.name.localeCompare(b.name,'zh-CN'))
  if(sort.value==='chars')return [...list].sort((a,b)=>b.chars-a.chars)
  return list
})
const count=computed(()=>Math.max(1,Math.ceil(filtered.value.length/8)))
async function refresh(){
  [documents.value,collections.value,trash.value]=await Promise.all([request<Doc[]>('documents'),request<any[]>('collections'),request<Doc[]>('documents-trash')])
  selected.value=selected.value.filter(id=>documents.value.some(d=>d.id===id));page.value=Math.min(page.value,count.value);emit('updated')
}
async function act(action:()=>Promise<void>){busy.value=true;error.value='';notice.value='';try{await action()}catch(e){error.value=(e as Error).message}finally{busy.value=false}}
async function upload(event:Event,doc?:Doc){
  const input=event.target as HTMLInputElement,files=Array.from(input.files||[]);input.value=''
  await act(async()=>{
    if(files.length>10)throw new Error('每次最多上传 10 份资料')
    const failures:string[]=[]
    for(const file of files){try{
      if(file.size>10*1024**2)throw new Error('资料超过 10 MiB')
      const result=await request<{id:string}>('documents'+(doc?'/'+doc.id:'')+'?filename='+encodeURIComponent(file.name)+(doc?'&expected_version='+doc.version:''),{method:doc?'PUT':'POST',body:file})
      if(collection.value&&!doc)await request('documents/'+result.id+'/collection',json({collection_id:collection.value},'PUT'))
    }catch(e){failures.push(file.name+' · '+(e as Error).message)}}
    await refresh();if(failures.length)throw new Error(failures.join('；'));notice.value=doc?'新版本已启用，历史面试保留原版本引用。':'资料已上传。'
  })
}
async function remove(doc:Doc){if(!window.confirm('将 '+doc.name+' 移入回收站？可恢复，历史引用将失效。'))return;await act(async()=>{await request('documents/'+doc.id,{method:'DELETE'});await refresh()})}
async function history(doc:Doc){await act(async()=>{versions.value=await request('documents/'+doc.id+'/versions');versionDoc.value=doc})}
function assign(doc:Doc,event:Event){
  const value=(event.target as HTMLSelectElement).value||null
  void act(async()=>{await request('documents/'+doc.id+'/collection',json({collection_id:value},'PUT'));await refresh()})
}
onMounted(()=>act(refresh))
</script>
<template>
<section class="panel knowledge-page">
  <header class="knowledge-header">
    <div class="title-with-icon">
      <span class="knowledge-title-icon" aria-hidden="true"><svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><ellipse cx="12" cy="5" rx="7" ry="3"/><path d="M5 5v6c0 1.7 3.1 3 7 3s7-1.3 7-3V5M5 11v6c0 1.7 3.1 3 7 3s7-1.3 7-3v-6"/></svg></span>
      <div><h1>知识库管理</h1><p class="muted">管理您的知识库文件与资料集合，选择授权资料用于面试。</p></div>
    </div>
    <label class="upload-button" :class="{disabled:busy}">
      <input type="file" multiple accept=".txt,.md,.pdf,.docx" :disabled="busy" aria-label="上传参考资料" @change="upload($event)">
      <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 16V4M7 9l5-5 5 5M4 17v2a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-2"/></svg>
      <span>上传知识库</span>
    </label>
  </header>
  <p class="knowledge-upload-hint">每份最大 10 MiB，PDF 最多 1000 页；支持文本型 PDF、DOCX、MD、TXT，最多选择 10 份授权资料。</p>
  <p v-if="error" role="alert">{{error}}</p><p v-if="notice" role="status">{{notice}}</p>

  <div class="knowledge-stats">
    <article class="knowledge-stat">
      <span class="stat-icon blue" aria-hidden="true"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><ellipse cx="12" cy="5" rx="7" ry="3"/><path d="M5 5v6c0 1.7 3.1 3 7 3s7-1.3 7-3V5M5 11v6c0 1.7 3.1 3 7 3s7-1.3 7-3v-6"/></svg></span>
      <div><span class="stat-label">知识库总数</span><strong class="stat-value">{{documents.length}}</strong></div>
    </article>
    <article class="knowledge-stat">
      <span class="stat-icon indigo" aria-hidden="true"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 5h16v14H4z"/><path d="m8 12 2.5 2.5L16 9"/></svg></span>
      <div><span class="stat-label">已选资料</span><strong class="stat-value">{{selected.length}}<small> / 10</small></strong></div>
    </article>
    <article class="knowledge-stat">
      <span class="stat-icon green" aria-hidden="true"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg></span>
      <div><span class="stat-label">资料集合</span><strong class="stat-value">{{collections.length}}</strong></div>
    </article>
  </div>

  <div class="knowledge-toolbar">
    <label class="knowledge-search">
      <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m16.5 16.5 4 4"/></svg>
      <input v-model="search" aria-label="搜索知识库名称" @input="page=1" placeholder="搜索知识库名称...">
    </label>
    <select v-model="sort" aria-label="排序方式" @change="page=1">
      <option value="recent">按时间排序</option>
      <option value="name">按名称排序</option>
      <option value="chars">按字数排序</option>
    </select>
    <select v-model="collection" aria-label="资料分类" @change="page=1">
      <option value="">全部分类</option>
      <option v-for="c in collections" :key="c.id" :value="c.id">{{c.name}}（{{c.documents}}）</option>
    </select>
  </div>

  <div v-if="filtered.length" class="knowledge-table-wrap">
    <table class="knowledge-table">
      <thead><tr><th>名称</th><th>分类</th><th>字数</th><th>版本</th><th class="actions-col">操作</th></tr></thead>
      <tbody>
        <tr v-for="doc in filtered.slice((page-1)*8,page*8)" :key="doc.id" class="document-row" :class="{'is-picked':selected.includes(doc.id)}">
          <td data-label="名称">
            <div class="doc-name-cell">
              <input type="checkbox" v-model="selected" :value="doc.id" :disabled="selected.length>=10&&!selected.includes(doc.id)" :aria-label="doc.name">
              <span class="doc-icon" aria-hidden="true"><svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M7 3h7l4 4v14H7z"/><path d="M14 3v4h4M10 12h6M10 16h6"/></svg></span>
              <div><b class="doc-title">{{doc.name}}</b><small>{{selected.includes(doc.id)?'已选用于面试':'点击勾选用于面试'}}</small></div>
            </div>
          </td>
          <td data-label="分类">
            <select class="category-select" :value="doc.collection_id||''" aria-label="所属集合" @change="assign(doc,$event)">
              <option value="">未分类</option>
              <option v-for="c in collections" :key="c.id" :value="c.id">{{c.name}}</option>
            </select>
          </td>
          <td data-label="字数"><span class="doc-metric">{{doc.chars.toLocaleString()}} 字</span></td>
          <td data-label="版本"><span class="version-chip">{{doc.version.slice(0,8)}}</span></td>
          <td data-label="操作">
            <div class="row-actions doc-actions">
              <a class="icon-button" :href="'/api/documents/'+doc.id" :download="doc.name" title="下载" aria-label="下载"><svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v11M7 11l5 5 5-5M4 20h16"/></svg></a>
              <label class="file-action icon-button" title="更新版本"><input type="file" accept=".txt,.md,.pdf,.docx" :disabled="busy" aria-label="更新版本" @change="upload($event,doc)"><svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 16V4M8 8l4-4 4 4M4 17v2a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-2"/></svg></label>
              <button class="text-button icon-button" aria-label="版本" title="历史版本" @click="history(doc)"><svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 12a8 8 0 1 0 2.3-5.7M4 4v4h4"/><path d="M12 8v4l3 2"/></svg></button>
              <button class="text-button icon-button danger" aria-label="移入回收站" title="移入回收站" @click="remove(doc)"><svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3M7 7l1 13h8l1-13M10 11v5M14 11v5"/></svg></button>
            </div>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
  <p v-if="!filtered.length" class="empty-state knowledge-empty">没有匹配的资料，可上传文件或调整搜索。</p>

  <div v-if="filtered.length" class="knowledge-pagination">
    <small>共 {{filtered.length}} 份 · 第 {{page}} / {{count}} 页</small>
    <div class="row-actions"><button class="secondary" :disabled="page===1" @click="page--">上一页</button><button class="secondary" :disabled="page===count" @click="page++">下一页</button></div>
  </div>

  <details v-if="versionDoc" open class="knowledge-panel version-panel">
    <summary>{{versionDoc.name}} 的历史版本</summary>
    <div v-for="v in versions" :key="v.version" class="section-heading knowledge-row">
      <span>{{v.version.slice(0,8)}} · {{v.chars}} 字</span>
      <button class="secondary" :disabled="v.version===versionDoc.version||busy" @click="act(async()=>{await request('documents/'+versionDoc!.id+'/restore',json({version:v.version,expected_version:versionDoc!.version}));versionDoc=undefined;await refresh()})">恢复此版本</button>
    </div>
  </details>

  <div class="knowledge-aux">
    <details class="knowledge-panel">
      <summary>管理资料集合</summary>
      <form class="inline-form" @submit.prevent="act(async()=>{await request('collections',json({name:newCollection}));newCollection='';await refresh()})">
        <label>新集合名称<input v-model.trim="newCollection" maxlength="80"></label>
        <button :disabled="busy||!newCollection">新建集合</button>
      </form>
      <div v-for="c in collections" :key="c.id" class="section-heading knowledge-row">
        <span>{{c.name}}（{{c.documents}}）</span>
        <button class="text-button" @click="act(async()=>{await request('collections/'+c.id,{method:'DELETE'});await refresh()})">移除集合，保留资料</button>
      </div>
      <small v-if="!collections.length">还没有资料集合，可在上方新建。</small>
    </details>
    <details class="knowledge-panel">
      <summary>回收站 · {{trash.length}} 份（可恢复）</summary>
      <div v-for="doc in trash" :key="doc.id" class="section-heading knowledge-row">
        <span>{{doc.name}}</span>
        <button class="secondary" @click="act(async()=>{await request('documents/'+doc.id+'/recover',{method:'POST'});await refresh()})">恢复资料</button>
      </div>
      <small>此处不提供永久清理，原文件与版本仍保留在本机。</small>
    </details>
  </div>
</section>
</template>
