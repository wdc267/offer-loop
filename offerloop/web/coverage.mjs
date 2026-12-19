import {spawnSync} from 'node:child_process'
import {mkdir,readdir,readFile,writeFile} from 'node:fs/promises'
import {resolve} from 'node:path'
import coverage from 'istanbul-lib-coverage'
const folder=resolve('../../tmp/frontend-coverage',String(Date.now()))
await mkdir(folder,{recursive:true})
const env={...process.env,OFFERLOOP_COVERAGE:'1',OFFERLOOP_COVERAGE_DIR:folder}
for(const args of [['run','build'],['test']]){
  const result=spawnSync(process.platform==='win32'?'npm.cmd':'npm',args,{env,stdio:'inherit',shell:process.platform==='win32'})
  if(result.status!==0)process.exit(result.status??1)
}
const map=coverage.createCoverageMap({})
for(const file of await readdir(folder)){
  if(!file.endsWith('.json'))continue
  const values=JSON.parse(await readFile(resolve(folder,file),'utf8'))
  for(const [path,value] of Object.entries(values))if(!path.includes('node_modules')&&/\.(vue|ts)$/.test(path))map.merge({[path]:value})
}

const summary=map.getCoverageSummary().toJSON()
await writeFile(resolve(folder,'summary.json'),JSON.stringify({summary,files:map.files().map(path=>({path,summary:map.fileCoverageFor(path).toSummary().toJSON()}))},null,2))
console.log('Frontend source line coverage:',summary.lines.pct+'%','Report:',resolve(folder,'summary.json'))
if(!map.files().length||summary.functions.total===0||summary.lines.pct<70)process.exit(1)
