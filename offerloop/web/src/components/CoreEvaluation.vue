<script setup lang="ts">
const props=defineProps<{
  summary?:string
  strengths?:string[]
  total?:number|null
  createdAt?:string
}>()
function formatTime(value?:string){
  if(!value)return '未记录'
  const date=new Date(value)
  return Number.isNaN(date.getTime())?value:date.toLocaleString('zh-CN',{hour12:false})
}
</script>
<template>
<section class="core-evaluation" aria-label="核心评价">
<div class="section-heading"><h2>核心评价</h2></div>
<div class="core-evaluation-body">
<p class="core-summary">{{summary||'旧分析没有核心评价，请重新分析生成。'}}</p>
<div class="core-metrics">
<div><span>总分</span><strong class="rating-total">{{total??'暂不计总分'}}<small v-if="total!==null"> / 100</small></strong></div>
<div><span>分析时间</span><b>{{formatTime(createdAt)}}</b></div>
</div>
<div class="strength-panel">
<h3>优势亮点</h3>
<ul v-if="strengths&&strengths.length" class="strength-tags">
<li v-for="(item,index) in strengths" :key="index">{{item}}</li>
</ul>
<p v-else class="muted">暂未识别到明确优势亮点，可补充更多真实项目细节后重新分析。</p>
</div>
</div>
</section>
</template>
