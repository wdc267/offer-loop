<script setup lang="ts">
import {ref} from 'vue'
const emit=defineEmits<{authenticated:[]}>()
const username=ref(''),password=ref(''),error=ref(''),busy=ref(false),register=ref(false)
async function submit(){
  busy.value=true;error.value=''
  const secret=password.value;password.value=''
  try{
    const result=await fetch('/api/auth/'+(register.value?'register':'login'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:username.value,password:secret})})
    const body=await result.json()
    if(!result.ok)throw new Error(body.detail||'登录失败')
    localStorage.setItem('offerloop.active-user',body.user_id)
    emit('authenticated')
  }catch(e){error.value=(e as Error).message}finally{busy.value=false}
}
</script>
<template><section class="panel login-panel"><h1>{{register?'创建账号':'登录 OfferLoop'}}</h1><p>使用平台提供的模型服务，简历和练习记录按账号隔离。</p><form @submit.prevent="submit"><label>用户名<input v-model.trim="username" minlength="3" maxlength="60" autocomplete="username" required></label><label>密码<input v-model="password" type="password" minlength="10" maxlength="128" :autocomplete="register?'new-password':'current-password'" required></label><p v-if="error" role="alert">{{error}}</p><button :disabled="busy">{{register?'注册并登录':'登录'}}</button><button type="button" class="text-button" @click="register=!register">{{register?'已有账号，去登录':'没有账号，去注册'}}</button></form></section></template>
