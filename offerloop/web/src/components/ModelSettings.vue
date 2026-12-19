<script setup lang="ts">
import {onMounted,ref} from 'vue'
const available=ref(false),mode=ref(''),error=ref('')
onMounted(async()=>{try{const response=await fetch('/api/settings/model');if(!response.ok)throw new Error('无法读取模型服务状态');const value=await response.json();available.value=value.available;mode.value=value.mode}catch(e){error.value=(e as Error).message}})
</script>
<template><section class="model-settings"><h2>平台模型服务</h2><p>由平台提供模型，无需填写 API Key。</p><p>{{mode==='demo'?'当前为离线演示模式':available?'平台模型服务已配置':'平台模型服务暂不可用，请联系管理员'}}</p><p v-if="error" role="alert">{{error}}</p></section></template>
