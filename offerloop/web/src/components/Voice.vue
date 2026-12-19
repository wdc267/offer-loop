<script setup lang="ts">
import {onBeforeUnmount,onMounted,ref} from 'vue'
const props=defineProps<{question:string,sessionId?:string,revision?:number}>()
const emit=defineEmits<{transcript:[text:string]}>()
const available=ref(false),message=ref(''),recording=ref(false),working=ref(false)
let recorder:MediaRecorder|undefined,stream:MediaStream|undefined,epoch=0,timer:ReturnType<typeof setTimeout>|undefined,request:AbortController|undefined,audio:HTMLAudioElement|undefined,url=''
onMounted(async()=>{try{available.value=(await (await fetch('/api/speech')).json()).available}catch{available.value=false}})
function release(){stream?.getTracks().forEach(t=>t.stop());stream=undefined;clearTimeout(timer)}
function cancel(){epoch++;request?.abort();if(recorder?.state==='recording')recorder.stop();release();recording.value=false;working.value=false}
function wav(buffer:AudioBuffer){
  if(buffer.duration>60||buffer.duration<=0)throw new Error('录音最长 60 秒')
  const samples=buffer.getChannelData(0),bytes=new ArrayBuffer(44+samples.length*2),view=new DataView(bytes)
  const text=(offset:number,value:string)=>{for(let i=0;i<value.length;i++)view.setUint8(offset+i,value.charCodeAt(i))}
  text(0,'RIFF');view.setUint32(4,36+samples.length*2,true);text(8,'WAVE');text(12,'fmt ');view.setUint32(16,16,true);view.setUint16(20,1,true);view.setUint16(22,1,true);view.setUint32(24,buffer.sampleRate,true);view.setUint32(28,buffer.sampleRate*2,true);view.setUint16(32,2,true);view.setUint16(34,16,true);text(36,'data');view.setUint32(40,samples.length*2,true)
  for(let i=0;i<samples.length;i++)view.setInt16(44+i*2,Math.max(-1,Math.min(1,samples[i]))*32767,true)
  return bytes
}
async function record(){
  if(recording.value){recorder?.stop();return}
  if(!available.value||!props.sessionId){message.value='平台语音服务未启用，请使用文字作答。';return}
  if(!navigator.mediaDevices?.getUserMedia||!window.MediaRecorder){message.value='当前浏览器不支持录音，请输入文字。';return}
  if(!window.confirm('录音将发送至平台配置的语音服务转写。请勿朗读不希望外发的个人信息，转写后需核对再提交。'))return
  const version=++epoch
  try{
    const incoming=await navigator.mediaDevices.getUserMedia({audio:true})
    if(version!==epoch){incoming.getTracks().forEach(t=>t.stop());return}
    stream=incoming;recorder=new MediaRecorder(incoming);const chunks:Blob[]=[]
    recorder.ondataavailable=e=>chunks.push(e.data)
    recorder.onstop=async()=>{
      release();recording.value=false
      if(version!==epoch)return
      working.value=true;const context=new AudioContext()
      try{
        const decoded=await context.decodeAudioData(await new Blob(chunks).arrayBuffer())
        if(version!==epoch)return
        request=new AbortController()
        const response=await fetch('/api/speech/transcribe?session_id='+props.sessionId+'&revision='+props.revision,{method:'POST',headers:{'Content-Type':'audio/wav'},body:wav(decoded),signal:request.signal})
        const value=await response.json();if(!response.ok)throw new Error(value.detail||'转写失败')
        if(version===epoch){emit('transcript',value.text);message.value='请核对并修改听写内容，再提交回答。'}
      }catch(e){if(version===epoch)message.value=(e as Error).message+'，可以继续文字作答。'}finally{await context.close();if(version===epoch)working.value=false}
    }
    recorder.start();recording.value=true;message.value='正在录音，点击结束录音后转写（最长 60 秒）。';timer=setTimeout(()=>recorder?.state==='recording'&&recorder.stop(),59000)
  }catch{release();message.value='麦克风不可用，请输入文字。'}
}
async function read(){
  if(available.value&&props.sessionId){
    try{const response=await fetch('/api/speech/synthesize',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({session_id:props.sessionId,revision:props.revision})});if(!response.ok)throw new Error();if(url)URL.revokeObjectURL(url);url=URL.createObjectURL(await response.blob());audio=new Audio(url);await audio.play();return}catch{message.value='平台播报失败，尝试浏览器朗读；仍可阅读题目。'}
  }
  if(!window.speechSynthesis){message.value='当前浏览器不支持朗读，请阅读题目。';return}
  speechSynthesis.cancel();const utterance=new SpeechSynthesisUtterance(props.question);utterance.lang='zh-CN';utterance.onerror=()=>{message.value='朗读中断，可以继续文字作答。'};speechSynthesis.speak(utterance)
}
onBeforeUnmount(()=>{cancel();audio?.pause();if(url)URL.revokeObjectURL(url);window.speechSynthesis?.cancel()})
</script>
<template><div class="voice-controls"><button class="secondary" type="button" :disabled="recording||working" @click="read">朗读问题</button><button class="secondary" type="button" :disabled="working" @click="record">{{recording?'结束录音':'语音输入'}}</button><button v-if="recording||working" type="button" class="text-button" @click="cancel">取消语音</button><p v-if="message" role="status">{{message}}</p></div></template>
