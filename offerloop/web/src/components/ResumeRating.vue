<script setup lang="ts">
import {computed} from 'vue'
type Dimension={key:string,name:string,max:number,score:number|null,evidence:{criterion:string,quote:string}[],gaps:string[]}
const props=defineProps<{rating:{version:string,method:string,scope:string,total:number|null,dimensions:Dimension[]}}>()
const point=(i:number,value:number)=>{
  const angle=2*Math.PI*i/5-Math.PI/2
  return [160+Math.cos(angle)*value,150+Math.sin(angle)*value]
}
const polygon=(radius:number)=>props.rating.dimensions.map((_,i)=>point(i,radius).join(',')).join(' ')
const result=computed(()=>props.rating.dimensions.map((d,i)=>point(i,94*(d.score??0)/d.max).join(',')).join(' '))
</script>
<template>
<section class="rating-panel" aria-label="简历评分">
<div class="section-heading"><h2>多维度评分</h2></div>
<div class="rating-chart">
<svg viewBox="0 0 320 300" role="img" aria-label="五维评分雷达图，具体分数见下方各维度">
<polygon v-for="radius in [23.5,47,70.5,94]" :key="radius" :points="polygon(radius)" fill="none" stroke="#dbe4f2"/>
<line v-for="(_,i) in rating.dimensions" :key="i" x1="160" y1="150" :x2="point(i,94)[0]" :y2="point(i,94)[1]" stroke="#dbe4f2"/>
<polygon :points="result" fill="#6366f1" fill-opacity=".35" stroke="#4f46e5" stroke-width="2"/>
<text v-for="(d,i) in rating.dimensions" :key="d.key" :x="point(i,123)[0]" :y="point(i,123)[1]" text-anchor="middle" dominant-baseline="middle" fill="#475569" font-size="12">{{d.name}}</text>
</svg>
</div>
<div class="rating-bars">
<div v-for="d in rating.dimensions" :key="'bar-'+d.key" class="rating-bar">
<span>{{d.name}}</span><b>{{d.score??'暂无'}} / {{d.max}}</b>
<progress :value="d.score??0" :max="d.max" :aria-label="d.name"/>
</div>
</div>
<div class="dimension-grid"><details v-for="d in rating.dimensions" :key="d.key" class="dimension-card"><summary>{{d.name}} <b>{{d.score??'暂无'}} / {{d.max}}</b></summary><progress :value="d.score??0" :max="d.max" :aria-label="d.name+'详情'"/>
<p v-if="d.score===null">缺少可识别要求，图中此项按零位置展示，不代表零分。</p>
<p v-for="e in d.evidence" :key="e.criterion"><b>{{e.criterion}}</b><br>{{e.quote}}</p>
<p v-for="gap in d.gaps" :key="gap" class="muted">待补充：{{gap}}。请根据真实经历补充依据。</p>
</details></div>
<small class="rating-scope">{{rating.method}} · {{rating.version}} · {{rating.scope}}</small>
</section>
</template>
