import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { EventEmitter } from 'node:events'
import { mkdtemp, readFile, realpath, rename, rm, stat, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'

const require = createRequire(import.meta.url)
const folder = await realpath(await mkdtemp(path.join(tmpdir(),'ledgerpdf-properties-ipc-')))
const chosen = path.join(folder,'original.pdf')
const output = path.join(folder,'saved.pdf')
const bytes = Buffer.from('%PDF-1.7 original')
const prepared = Buffer.from('%PDF-1.7 corrected')
const hash = data => createHash('sha256').update(data).digest('hex')
const digest = hash(bytes)
const review = 'c'.repeat(64)
const handlers = new Map()
const sender = Object.assign(new EventEmitter(),{mainFrame:{},isDestroyed:() => false})
const event = {sender,senderFrame:sender.mainFrame}
const invoke = (action,...args) => handlers.get('properties:'+action)(event,...args)
let beforePreview = async result => result
let afterPrepare = async result => result
let cancelSave = false, cancelOpen = false, trusted = true, activePrivate = false
let dialogOutput = output

try {
  const bundle = path.join(folder,'properties.cjs')
  await build({entryPoints:[fileURLToPath(new URL('../src/main/document-properties.ts',import.meta.url))],outfile:bundle,
    bundle:true,platform:'node',format:'cjs',external:['electron'],logLevel:'silent'})
  const Module = require('node:module')
  const prior = Module._load
  let register
  try {
    Module._load = function(name,...rest) {
      if (name === 'electron') return { BrowserWindow:{fromWebContents:() => null},
        ipcMain:{handle:(key,fn) => handlers.set(key,fn)} }
      return prior.call(this,name,...rest)
    }
    register = require(bundle).registerDocumentPropertiesIpc
  } finally { Module._load = prior }
  const changes = {title:'New title',language:'en-US'}
  register({hiddenDevTest:false, isActiveWorkingCopy:() => activePrivate,
    assertTrusted:() => { if (!trusted) throw Error('untrusted') },
    dialog:{showOpenDialog:async () => ({canceled:cancelOpen,filePaths:[chosen]}),
      showSaveDialog:async () => ({canceled:cancelSave,filePath:dialogOutput})},
    runEngine:async command => {
      if (command.cmd === 'document_properties_info' && path.basename(command.path) === 'draft.pdf') {
        return {ok:true,result:{source_sha256:hash(await readFile(command.path)),page_count:1,
          title:'New title',language:'en-US',display_doc_title:false}}
      }
      assert.equal(command.path,chosen)
      const base = {source_sha256:digest,page_count:1}
      if (command.cmd === 'document_properties_info')
        return {ok:true,result:{...base,title:'Old title',language:'en-US',display_doc_title:false}}
      assert.equal(command.source_sha256,digest)
      assert.deepEqual(command.changes,changes)
      if (command.cmd === 'document_properties_preview') return {ok:true,result:await beforePreview({
        ...base,changed_fields:['title'],preview_sha256:review,display_doc_title:false})}
      assert.equal(command.cmd,'document_properties_apply')
      assert.equal(command.preview_sha256,review)
      assert.equal(path.basename(command.output),'draft.pdf')
      assert.notEqual(command.output,output)
      await writeFile(command.output,prepared)
      return {ok:true,result:await afterPrepare({...base,changed_fields:['title'],output_sha256:hash(prepared)})}
    }})
  await writeFile(chosen,bytes)
  let selected = await invoke('choose')
  const preview = () => invoke('preview',selected.sourceId,changes)
  const save = () => invoke('save',selected.sourceId,changes,review)
  assert.deepEqual(Object.keys(selected).sort(),['info','name','sourceId'])
  assert.equal(selected.info.title,'Old title')
  await assert.rejects(save(),/PREVIEW_CHANGED/)
  await assert.rejects(invoke('preview',selected.sourceId,{title:'Old title'}),/NO_CHANGE/)
  await assert.rejects(invoke('preview',chosen,changes))
  await assert.rejects(handlers.get('properties:preview')({sender,senderFrame:{}},selected.sourceId,changes))
  const other = Object.assign(new EventEmitter(),{mainFrame:{},isDestroyed:() => false})
  await assert.rejects(handlers.get('properties:preview')({sender:other,senderFrame:other.mainFrame},selected.sourceId,changes))
  for (const fn of [r => ({...r,preview_sha256:'x'}),r => ({...r,source_sha256:'d'.repeat(64)}),
    r => ({...r,page_count:2}),r => ({...r,changed_fields:['language']}),r => ({...r,display_doc_title:true})]) {
    beforePreview = fn
    await assert.rejects(preview(),/VERIFY_FAILED/)
  }
  beforePreview = async r => { await invoke('invalidate',selected.sourceId); return r }
  await assert.rejects(preview(),/PREVIEW_CHANGED/)
  beforePreview = async r => r
  await preview()
  cancelOpen = true
  assert.equal(await invoke('choose'),null)
  cancelOpen = false
  await assert.rejects(invoke('save',selected.sourceId,{title:'Different'},review),/PREVIEW_CHANGED/)
  cancelSave = true
  assert.equal(await save(),null)
  cancelSave = false
  await invoke('invalidate',selected.sourceId)
  await assert.rejects(save(),/PREVIEW_CHANGED/)
  await preview()
  afterPrepare = async r => { await invoke('close',selected.sourceId); return r }
  await assert.rejects(save(),/SOURCE_CHANGED/)
  await assert.rejects(stat(output),{code:'ENOENT'})
  selected = await invoke('choose')
  await preview()
  afterPrepare = async r => { trusted=false; return r }
  await assert.rejects(save())
  trusted = true
  await assert.rejects(stat(output),{code:'ENOENT'})
  afterPrepare = async r => { await rename(chosen,path.join(folder,'old.pdf')); await writeFile(chosen,bytes); return r }
  await assert.rejects(save(),/SOURCE_CHANGED/)
  await assert.rejects(stat(output),{code:'ENOENT'})
  selected = await invoke('choose')
  await preview()
  afterPrepare = async r => ({...r,output_sha256:'f'.repeat(64)})
  await assert.rejects(save())
  await assert.rejects(stat(output),{code:'ENOENT'})
  afterPrepare = async r => r
  await writeFile(output,'existing')
  await assert.rejects(save(),/OUTPUT_EXISTS/)
  assert.equal(await readFile(output,'utf8'),'existing')
  dialogOutput = path.join(folder,'new-output.pdf')
  const saved = await save()
  assert.deepEqual(saved,{name:'new-output.pdf',sha256:hash(prepared)})
  assert.deepEqual(await readFile(dialogOutput),prepared)
  assert.deepEqual(await readFile(chosen),bytes)
  await assert.rejects(save(),/PREVIEW_CHANGED/)
  activePrivate = true
  await assert.rejects(invoke('choose'))
  console.log('PDF properties IPC passed. Verified exact preview, trusted window, revocation before publication, source identity and exclusive output.')
} finally { await rm(folder,{recursive:true,force:true}) }
