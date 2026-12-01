import{useEffect,useMemo,useState,useRef}from"react";
import{apiFetch,API}from"./api";
import{RefreshCw,Activity,ZoomIn,ZoomOut,RotateCcw,ChevronLeft,ChevronRight}from"lucide-react";
type Candle={time:number;open:number;high:number;low:number;close:number;volume:number};
export default function OmonuxMarketChart({interval,onNotice}:{interval:string;onNotice:(s:string)=>void}){
 const[symbol,S]=useState("BTCUSDT"),[candles,C]=useState<Candle[]>([]),[busy,B]=useState(false),[markets,SM]=useState<string[]>(["BTCUSDT","ETHUSDT","SOLUSDT"]),[streamStatus,ST]=useState("Connecting"),[liveCandle,LC]=useState<Candle|null>(null),[quoteTime,QT]=useState("");const[marketQuery,MQ]=useState("");const generation=useRef(0),requestInFlight=useRef(false),requestController=useRef<AbortController|null>(null),dragStart=useRef<{x:number;offset:number}|null>(null),candlesRef=useRef<Candle[]>([]),quoteCandleRef=useRef<Candle|null>(null),lastWebsocketData=useRef(0),lastQuoteReceived=useRef(0);const reportStreamStatus=(message:string)=>{if(message.startsWith("LIVE")||Date.now()-lastQuoteReceived.current>15000)ST(message)};const[visibleCount,VC]=useState(60),[offset,SO]=useState(0),[hover,SH]=useState<Candle|null>(null);
 async function load(){if(requestInFlight.current)return;const id=++generation.current,controller=new AbortController();requestController.current=controller;requestInFlight.current=true;B(true);try{const r=await apiFetch(API+"/api/v1/trading/market/"+symbol+"?interval="+interval+"&limit=100",{signal:AbortSignal.any([controller.signal,AbortSignal.timeout(12000)])});const d=await r.json();if(!r.ok)throw Error(d.detail||"Candlestick data unavailable");if(id===generation.current){candlesRef.current=d.candles||[];C(candlesRef.current)}}catch(e){if(id===generation.current&&!controller.signal.aborted)onNotice(e instanceof Error?e.message:"Market chart unavailable")}finally{if(requestController.current===controller){requestController.current=null;requestInFlight.current=false}if(id===generation.current)B(false)}}
 useEffect(()=>{apiFetch(API+"/api/v1/trading/universe").then(r=>r.ok?r.json():null).then(d=>{if(Array.isArray(d?.symbols))SM(d.symbols)}).catch(()=>{})},[]);
 useEffect(()=>{C([]);candlesRef.current=[];quoteCandleRef.current=null;lastWebsocketData.current=0;lastQuoteReceived.current=0;LC(null);QT("");SO(0);SH(null);void load();const timer=window.setInterval(()=>{if(!document.hidden)void load()},30000);return()=>{generation.current++;requestController.current?.abort();requestController.current=null;requestInFlight.current=false;window.clearInterval(timer)}},[symbol,interval]);
 useEffect(()=>{
  let ws:WebSocket|null=null, retry:number|undefined, handshake:number|undefined, staleCheck:number|undefined;
  type StreamUpdate={candle:Candle;closed:boolean};
  type StreamEndpoint={name:string;url:()=>string;subscribe?:string;parse:(message:any)=>StreamUpdate|null};
  let stopped=false, failures=0, endpointIndex=0, lastCandleAt=0, connectedAt=0;
  const minute=({"5m":"5","15m":"15","30m":"30","1h":"60","4h":"240","1d":"D"} as Record<string,string>)[interval]||"30";
  const binanceParser=(message:any):StreamUpdate|null=>{const k=message?.k;if(!k||message.s!==symbol)return null;return{candle:{time:Number(k.t),open:Number(k.o),high:Number(k.h),low:Number(k.l),close:Number(k.c),volume:Number(k.v)},closed:k.x===true}};
  const endpoints:StreamEndpoint[]=[
   {name:"Binance · 443",url:()=>"wss://stream.binance.com:443/ws/"+symbol.toLowerCase()+"@kline_"+interval,parse:binanceParser},
   {name:"Binance · 9443",url:()=>"wss://stream.binance.com:9443/ws/"+symbol.toLowerCase()+"@kline_"+interval,parse:binanceParser},
   {name:"Bybit",url:()=>"wss://stream.bybit.com/v5/public/spot",subscribe:JSON.stringify({op:"subscribe",args:[`kline.${minute}.${symbol}`]}),parse:(message:any)=>{const row=Array.isArray(message?.data)?message.data[0]:null;if(!row||!String(message?.topic||"").startsWith(`kline.${minute}.${symbol}`))return null;return{candle:{time:Number(row.start),open:Number(row.open),high:Number(row.high),low:Number(row.low),close:Number(row.close),volume:Number(row.volume)},closed:row.confirm===true}}},
  ];
  const schedule=(delay:number)=>{if(stopped)return;reportStreamStatus("Reconnecting");retry=window.setTimeout(connect,delay)};
  const connect=()=>{
   if(stopped||document.hidden)return;
   const endpoint=endpoints[endpointIndex++%endpoints.length];
   reportStreamStatus(`Connecting · ${endpoint.name}`);lastCandleAt=0;connectedAt=Date.now();
   try{
    ws=new WebSocket(endpoint.url());
    handshake=window.setTimeout(()=>{if(ws?.readyState===WebSocket.CONNECTING){reportStreamStatus(`Switching feed · ${endpoint.name} timed out`);ws.close()}},9000);
    ws.onopen=()=>{if(handshake!==undefined)window.clearTimeout(handshake);if(endpoint.subscribe)ws?.send(endpoint.subscribe);reportStreamStatus(`Connected · ${endpoint.name} · waiting for data`);connectedAt=Date.now()};
    ws.onmessage=e=>{try{const parsed=endpoint.parse(JSON.parse(e.data));if(!parsed)return;const candle=parsed.candle;if(![candle.time,candle.open,candle.high,candle.low,candle.close,candle.volume].every(Number.isFinite)||candle.close<=0)return;lastCandleAt=Date.now();lastWebsocketData.current=lastCandleAt;failures=0;ST(`LIVE · ${endpoint.name}`);if(parsed.closed){quoteCandleRef.current=null;LC(null);C(prev=>{const next=[...prev.filter(x=>x.time!==candle.time),candle].sort((a,b)=>a.time-b.time).slice(-100);candlesRef.current=next;return next})}else LC(candle)}catch{}};
    ws.onerror=()=>{reportStreamStatus(`Feed error · ${endpoint.name}; switching`);ws?.close()};
    ws.onclose=()=>{if(handshake!==undefined)window.clearTimeout(handshake);if(stopped)return;failures++;reportStreamStatus(`Reconnecting · ${endpoint.name}`);schedule(Math.min(15000,1000*2**Math.min(failures-1,4)))};
   }catch{failures++;schedule(Math.min(15000,1000*2**Math.min(failures-1,4)))}
  };
  staleCheck=window.setInterval(()=>{if(stopped||document.hidden)return;const reference=lastCandleAt||connectedAt;if(reference&&Date.now()-reference>20000){ST("Feed stalled · switching source");ws?.close()}},5000);
  const onVisibility=()=>{if(!document.hidden){void load();if(ws)ws.close();else connect()}};
  document.addEventListener("visibilitychange",onVisibility);connect();
  return()=>{stopped=true;if(retry!==undefined)window.clearTimeout(retry);if(handshake!==undefined)window.clearTimeout(handshake);if(staleCheck!==undefined)window.clearInterval(staleCheck);document.removeEventListener("visibilitychange",onVisibility);ws?.close()}
 },[symbol,interval]);
 // The browser WebSocket can be blocked by a network or browser policy. Keep
 // the chart moving with read-only public last-price snapshots from our server.
 useEffect(()=>{
  let stopped=false,inFlight=false,timer:number|undefined;
  const intervalMs=({"5m":300000,"15m":900000,"30m":1800000,"1h":3600000,"4h":14400000,"1d":86400000} as Record<string,number>)[interval]||1800000;
  const poll=async()=>{
   if(stopped)return;
   if(document.hidden){timer=window.setTimeout(poll,5000);return}
   if(inFlight){timer=window.setTimeout(poll,1000);return}
   inFlight=true;const started=Date.now();
   try{
    const response=await apiFetch(API+"/api/v1/trading/market/quote/"+symbol,{signal:AbortSignal.timeout(10000)});
    const data=await response.json();if(!response.ok)throw Error(data.detail||"Quote unavailable");
    const price=Number(data.price);if(!Number.isFinite(price)||price<=0)throw Error("Invalid quote");
    if(!stopped&&lastWebsocketData.current<=started){
     const now=Date.now(),bucket=Math.floor(now/intervalMs)*intervalMs,prior=quoteCandleRef.current;
     const base=prior&&prior.time===bucket?prior:{time:bucket,open:candlesRef.current[candlesRef.current.length-1]?.close??price,high:price,low:price,close:price,volume:0};
     const candle={...base,high:Math.max(base.high,price),low:Math.min(base.low,price),close:price,volume:0};
     quoteCandleRef.current=candle;LC(candle);QT(data.observed_at||new Date(now).toISOString());lastQuoteReceived.current=now;
     ST("SNAPSHOT · "+String(data.source||"public quote")+" · refreshes about every 5s");
    }
   }catch{
    if(!stopped&&Date.now()-lastQuoteReceived.current>15000&&Date.now()-lastWebsocketData.current>15000)
     ST("Quote unavailable · retrying");
   }finally{inFlight=false;if(!stopped)timer=window.setTimeout(poll,5000)}
  };
  const visible=()=>{if(!document.hidden){if(timer!==undefined)window.clearTimeout(timer);void poll()}};
  document.addEventListener("visibilitychange",visible);timer=window.setTimeout(poll,500);
  return()=>{stopped=true;if(timer!==undefined)window.clearTimeout(timer);document.removeEventListener("visibilitychange",visible)};
 },[symbol,interval]);
 const displayed=useMemo(()=>liveCandle?[...candles.filter(x=>x.time!==liveCandle.time),liveCandle].sort((a,b)=>a.time-b.time).slice(-100):candles,[candles,liveCandle]);
 const visible=useMemo(()=>displayed.slice(Math.max(0,displayed.length-visibleCount-offset),displayed.length-offset),[displayed,visibleCount,offset]);
 const chart=useMemo(()=>{if(!visible.length)return null;const W=1000,H=340,left=68,right=16,top=18,priceBottom=250,volBottom=320;const lows=visible.map(x=>x.low),highs=visible.map(x=>x.high),min=Math.min(...lows),max=Math.max(...highs),range=max-min||1,maxVol=Math.max(...visible.map(x=>x.volume),1),plotW=W-left-right,step=plotW/visible.length,body=Math.max(2,step*.62);const y=(v:number)=>top+(max-v)/range*(priceBottom-top);return{W,H,left,right,top,priceBottom,volBottom,min,max,step,body,y,maxVol,items:visible.map((c,i)=>({c,x:left+step*(i+.5),up:c.close>=c.open,yt:y(Math.max(c.open,c.close)),yb:y(Math.min(c.open,c.close))}))}},[visible]);
 return <section className="panel omx-chart"><div className="portfoliohead"><div><h3>Market candlestick chart</h3><small>Exchange candles with server-side Binance, Bybit and Coinbase price snapshots if the browser feed stalls</small></div><div className="signaltools"><input aria-label="Search chart markets" placeholder="Search 50 markets…" value={marketQuery} onChange={e=>MQ(e.target.value.toUpperCase())} style={{maxWidth:160}}/><select aria-label="Chart market" value={symbol} onChange={e=>S(e.target.value)}>{markets.filter(m=>m.includes(marketQuery)||m===symbol).map(m=><option key={m} value={m}>{m.replace(/USDT$/," / USDT")}</option>)}</select><span role="status" style={{color:streamStatus.startsWith("LIVE")||streamStatus.startsWith("SNAPSHOT")?"#4ade80":"#fbbf24",fontSize:12}}>{streamStatus.startsWith("LIVE")||streamStatus.startsWith("SNAPSHOT")?"● ":""}{streamStatus}</span><button className="secondary" disabled={busy} onClick={load}><RefreshCw size={13}/>{busy?"Loading":"Refresh"}</button></div></div>
 {chart?<><div className="omx-chart-interactions" style={{display:"flex",gap:8,alignItems:"center",flexWrap:"wrap",margin:"12px 0"}}><button className="secondary" type="button" onClick={()=>SO(o=>Math.min(Math.max(0,displayed.length-visibleCount),o+10))} aria-label="Pan chart to older candles"><ChevronLeft size={15}/> Older</button><button className="secondary" type="button" onClick={()=>SO(o=>Math.max(0,o-10))} disabled={offset===0} aria-label="Pan chart to newer candles">Newer <ChevronRight size={15}/></button><button className="secondary" type="button" onClick={()=>{VC(n=>Math.max(15,n-15));SO(0)}} aria-label="Zoom chart in"><ZoomIn size={15}/> Zoom in</button><button className="secondary" type="button" onClick={()=>{VC(n=>Math.min(100,n+15));SO(0)}} aria-label="Zoom chart out"><ZoomOut size={15}/> Zoom out</button><button className="secondary" type="button" onClick={()=>{VC(60);SO(0);SH(null)}}><RotateCcw size={15}/> Reset view</button><small style={{opacity:.8}}>Drag chart horizontally to explore · {visible.length} candles shown · {markets.length} markets available</small></div><div className="omx-chart-scroll" style={{touchAction:"pan-y",cursor:"grab"}} onPointerDown={e=>{if(e.button!==0)return;dragStart.current={x:e.clientX,offset};e.currentTarget.setPointerCapture(e.pointerId)}} onPointerMove={e=>{if(!dragStart.current)return;const width=e.currentTarget.getBoundingClientRect().width||1;const delta=Math.round((e.clientX-dragStart.current.x)/width*visibleCount);SO(Math.max(0,Math.min(Math.max(0,displayed.length-visibleCount),dragStart.current.offset+delta)))}} onPointerUp={e=>{dragStart.current=null;if(e.currentTarget.hasPointerCapture(e.pointerId))e.currentTarget.releasePointerCapture(e.pointerId)}} onPointerCancel={()=>{dragStart.current=null}}><svg viewBox="0 0 1000 340" role="img" aria-label={symbol+" candlestick and volume chart"} className="omx-candle-svg" onMouseLeave={()=>SH(null)}>{Array.from({length:5},(_,i)=>{const v=chart.max-(chart.max-chart.min)*i/4,y=chart.y(v);return <g key={i}><line x1={chart.left} x2={984} y1={y} y2={y} stroke="currentColor" opacity=".12"/><text x="8" y={y+4} fill="currentColor" opacity=".7" fontSize="12">{v.toLocaleString(undefined,{maximumFractionDigits:2})}</text></g>})}<line x1={chart.left} x2={984} y1="266" y2="266" stroke="currentColor" opacity=".2"/>{chart.items.map(({c,x,up,yt,yb},i)=><g key={c.time} onMouseEnter={()=>SH(c)}><line x1={x} x2={x} y1={chart.y(c.high)} y2={chart.y(c.low)} stroke={up?"#16a34a":"#dc2626"} strokeWidth="1.5"/><rect x={x-chart.body/2} y={yt} width={chart.body} height={Math.max(1,yb-yt)} fill={up?"#16a34a":"#dc2626"} rx="1"/><rect x={x-chart.body/2} y={268} width={chart.body} height={Math.max(1,c.volume/chart.maxVol*48)} fill={up?"#16a34a":"#dc2626"} opacity=".45"/></g>)}<text x={chart.left} y="334" fill="currentColor" opacity=".7" fontSize="11">Volume</text></svg></div>{hover&&<div role="status" style={{display:"flex",gap:15,flexWrap:"wrap",padding:"10px 0",fontSize:12}}><b>{new Date(hover.time).toLocaleString()}</b><span>O {hover.open.toLocaleString()}</span><span>H {hover.high.toLocaleString()}</span><span>L {hover.low.toLocaleString()}</span><span>C {hover.close.toLocaleString()}</span><span>Volume {hover.volume.toLocaleString()}</span></div>}<div className="omx-chart-foot"><b>{liveCandle?"Live price":"Latest close"}: {Number(liveCandle?.close??candles[candles.length-1].close).toLocaleString(undefined,{maximumFractionDigits:6})}</b><span>{candles.length} historical candles · {interval} · {streamStatus}{quoteTime?` · snapshot ${new Date(quoteTime).toLocaleTimeString()}`:""}</span></div>{streamStatus.startsWith("SNAPSHOT")&&<small className="omx-chart-snapshot-note">The forming candle uses public last-price snapshots. Its volume is unavailable; historical candles remain exchange-reported.</small>}</>:<div className="empty"><Activity/><b>{busy?"Loading candles...":"No candle data available"}</b><small>Try another market or refresh the chart.</small></div>}</section>
}
