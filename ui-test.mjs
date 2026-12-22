import {JSDOM} from "jsdom";
import assert from "node:assert/strict";
import {once} from "node:events";
const url=process.env.DATAMIND_EVAL_URL ?? "http://127.0.0.1:8092/";
globalThis.TextDecoder ??= (await import("node:util")).TextDecoder;
const dom=await JSDOM.fromURL(url,{resources:"usable",runScripts:"dangerously",pretendToBeVisual:true,
 beforeParse(w){
   w.TextDecoder=TextDecoder
   w.fetch=(path,opts)=>fetch(new URL(path,url),opts)
   w.HTMLCanvasElement.prototype.getContext=()=>({measureText:s=>({width:String(s).length*9})})
   Object.defineProperty(w.HTMLElement.prototype,"clientWidth",{get(){return 800}})
   Object.defineProperty(w.HTMLElement.prototype,"clientHeight",{get(){return 290}})
 }})
const w=dom.window
try{
 if(w.document.readyState!=="complete") await once(w,"load")
 const $=sel=>w.document.querySelector(sel)
 async function click(sel,n){
   $(sel).click()
   for(let i=0;i<400 && $('input').disabled;i++)await new Promise(resolve=>setTimeout(resolve,100))
   assert.equal($('#notice').textContent,'')
   assert.equal($('table').rows.length,n+1)
   assert.ok($('#chart svg path'))
   assert.ok($('#execution ol').children.length>=6)
   assert.ok($('pre').textContent.includes('FROM sales'))
 }
 await click('#examples button',5)
 const chart=w.echarts.getInstanceByDom($('#chart'))
 const values=()=>chart.getOption().series[0].data
 const column=i=>Array.from($('table').rows).slice(1).map(r=>Number(r.cells[i].textContent))
 assert.deepEqual([...values()],column(1))
 $('select').value='退款率'
 $('select').dispatchEvent(new w.Event('change'))
 assert.deepEqual([...values()],column(2))
 await click('#results nav button:nth-child(2)',1)
 assert.match($('#meta').textContent,/沿用上轮/)
 $('#reset').click()
 assert.ok($('#results').hidden)
 await click('#examples button:last-child',12)
 assert.equal(chart.getOption().series[0].type,'line')
 $('input').value='各地区退款情况'
 $('form').requestSubmit()
 for(let i=0;i<400 && $('input').disabled;i++)await new Promise(resolve=>setTimeout(resolve,100))
 assert.equal($('#clarify').children.length,2)
 await click('#clarify button:last-child',5)
 assert.equal($('select').value,'退款率')
 console.log("SSE, clarification, SVG, metric, table, follow-up, reset and trend passed")
}finally{w.close()}
