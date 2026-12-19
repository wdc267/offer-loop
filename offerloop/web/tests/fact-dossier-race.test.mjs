import {test} from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {transpileModule,ModuleKind} from 'typescript'
import {ref,reactive,watch,effectScope,nextTick} from 'vue'

// Execute the component's actual setup script with controlled network responses.
const source=readFileSync(new URL('../src/components/FactDossier.vue',import.meta.url),'utf8')
  .split('<script setup lang="ts">')[1].split('</script>')[0]
  .replace(/^import .*$/gm,'')
const script=transpileModule(source,{compilerOptions:{module:ModuleKind.CommonJS}}).outputText
const setup=new Function('ref','watch','onBeforeUnmount','request','json','defineProps','defineEmits',
  script+'\nreturn {dossier,error,notice,busy,save}')
const data=title=>({revision:0,resume_revision:0,stale:false,records:[{id:title,title,text:title}]})
const tick=async()=>{await Promise.resolve();await nextTick()}
function fixture(t){
  const props=reactive({resumeId:'A',resumeRevision:0}),pending=[],events=[]
  const scope=effectScope()
  t.after(()=>scope.stop())
  const state=scope.run(()=>setup(ref,watch,fn=>t.after(fn),(path,body)=>new Promise((resolve,reject)=>{
    pending.push({path,body,resolve,reject})
  }),(body,method)=>({body,method}),()=>props,()=>event=>events.push(event)))
  return {props,pending,events,state}
}

test('late load cannot overwrite another resume or repopulate loading editor',async t=>{
  const {props,pending,state}=fixture(t)
  props.resumeId='B'
  assert.equal(state.dossier.value,undefined)
  await state.save()
  assert.equal(pending.length,2)
  pending[1].resolve(data('B'));await tick()
  pending[0].resolve(data('A'));await tick()
  assert.equal(state.dossier.value.records[0].title,'B')
  const saving=state.save()
  assert.equal(pending[2].path,'resumes/B/dossier')
  assert.equal(pending[2].body.body.records[0].title,'B')
  pending[2].resolve(data('B'));await saving
})

test('switch clears loaded records and suppresses obsolete load failures',async t=>{
  const {props,pending,state}=fixture(t)
  pending[0].resolve(data('A'));await tick()
  props.resumeId='B'
  assert.equal(state.dossier.value,undefined)
  props.resumeRevision=1
  pending[1].reject(new Error('obsolete error'));await tick()
  assert.equal(state.error.value,'')
  pending[2].resolve({...data('B'),resume_revision:1});await tick()
  assert.equal(state.dossier.value.records[0].title,'B')
})

for(const failed of [false,true])test(`obsolete save ${failed?'failure':'success'} cannot affect new selection`,async t=>{
  const {props,pending,state,events}=fixture(t)
  pending[0].resolve(data('A'));await tick()
  const saveA=state.save()
  props.resumeId='B'
  pending[2].resolve(data('B'));await tick()
  const saveB=state.save()
  if(failed)pending[1].reject(new Error('obsolete save'))
  else pending[1].resolve(data('A'))
  await saveA
  assert.equal(state.dossier.value.records[0].title,'B')
  assert.equal(state.busy.value,true)
  assert.equal(state.error.value,'')
  assert.equal(state.notice.value,'')
  assert.deepEqual(events,[])
  pending[3].resolve(data('B'));await saveB
  assert.equal(state.busy.value,false)
  assert.deepEqual(events,['saved'])
})
