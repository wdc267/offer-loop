<script setup lang="ts">
import {onMounted,ref} from 'vue'
import {request} from '../api'
const emit=defineEmits<{open:[id:string]}>()
const data=ref<any>({profiles:[],tasks:[]}),role=ref(''),error=ref('')
async function refresh(){try{data.value=await request('progress'+(role.value?'?role='+encodeURIComponent(role.value):''))}catch(e){error.value=(e as Error).message}}
onMounted(refresh)
</script>
<template><section class="panel progress-panel"><div class="section-heading"><h2>岗位画像与改进任务</h2><button class="text-button" @click="refresh">刷新画像</button></div><p class="muted">仅从有效报告提取证据；示例、待评和未考察分开显示。</p><label>筛选岗位<input v-model="role" placeholder="输入完整岗位名称" @change="refresh"></label><p v-if="error" role="alert">{{error}}</p><p v-if="!data.profiles.length">完成一次练习后，可在此查看岗位考点与改进任务。</p><details v-for="(profile,i) in data.profiles" :key="i"><summary>{{profile.role}} · Skill v{{profile.skill_version||'历史'}}</summary><div v-for="(topic,k) in profile.topics" :key="k" class="section-heading"><span>{{topic.name}}</span><small>{{topic.status}} · 待评 {{topic.pending}}</small></div></details><details v-if="data.tasks.length"><summary>需要复练的任务 · {{data.tasks.length}}</summary><article v-for="task in data.tasks" :key="task.id"><b>{{task.role}} · {{task.topic}} · {{task.status}}</b><blockquote>{{task.quote}}</blockquote><p>{{task.action}}</p><button class="secondary" @click="emit('open',task.session_id)">查看原答与复练</button></article></details></section></template>
