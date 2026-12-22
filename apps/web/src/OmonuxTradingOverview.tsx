import {useCallback, useEffect, useState} from "react";
import {Activity, ArrowDown, ArrowUpRight, Bot, RefreshCw, ShieldCheck, Sparkles} from "lucide-react";
import {API, apiFetch} from "./api";
import "./omonux-trading-overview.css";

type Readiness = {ok:boolean; detail:string};
type OverviewState = {ai:Readiness; crypto:Readiness; alpaca:Readiness; safety:Readiness; updated:string};

const initial:OverviewState = {
  ai:{ok:false,detail:"Checking saved AI provider"},
  crypto:{ok:false,detail:"Checking 50-market paper engine"},
  alpaca:{ok:false,detail:"Checking Alpaca Paper connection"},
  safety:{ok:false,detail:"Checking shared emergency stop"},
  updated:"",
};

function failureReason(value:PromiseSettledResult<unknown>, fallback:string) {
  if(value.status==="fulfilled") return fallback;
  const reason=value.reason;
  return reason instanceof Error && reason.message ? reason.message : fallback;
}

async function get(path:string) {
  let lastError:unknown;
  for(let attempt=0;attempt<2;attempt++) {
    try {
      const response=await apiFetch(API+path,{signal:AbortSignal.timeout(60000),cache:"no-store"});
      const data=await response.json().catch(()=>null);
      if(!response.ok) {
        const message=typeof data?.detail==="string"?data.detail:`Service returned HTTP ${response.status}`;
        const error=new Error(message);
        if(response.status<500 && response.status!==429) throw error;
        lastError=error;
      } else {
        if(data===null || typeof data!=="object") throw new Error("Service returned an invalid status response");
        return data;
      }
    } catch(error) {
      lastError=error;
      if(error instanceof Error && /HTTP 4\d\d/.test(error.message) && !/HTTP 429/.test(error.message)) throw error;
    }
    if(attempt===0) await new Promise(resolve=>window.setTimeout(resolve,700));
  }
  throw lastError instanceof Error?lastError:new Error("Status check failed after retry");
}

export default function OmonuxTradingOverview({onNavigate}:{onNavigate:(page:string)=>void}) {
  const [state,S]=useState(initial),[busy,B]=useState(false),[error,E]=useState("");
  const refresh=useCallback(async()=>{
    B(true);
    try {
      const [integrations,crypto,safety,stock]=await Promise.allSettled([
        get("/api/v1/trading/integrations/status"),
        get("/api/v1/trading/auto/status"),
        get("/api/v1/trading/safety/status"),
        get("/api/v1/trading/alpaca-paper-auto"),
      ]);
      const next={...initial};
      if(integrations.status==="fulfilled") {
        const secrets=integrations.value?.secrets||{};
        const present=Boolean(secrets.ai_api_key&&secrets.ai_base_url&&secrets.ai_model);
        next.ai={ok:present,detail:present?"Provider credentials saved · one shared provider for research and council":"Add AI key, base URL and model in Connect API"};
        const alpaca=Boolean(secrets.alpaca_paper_api_key&&secrets.alpaca_paper_api_secret);
        next.alpaca={ok:alpaca,detail:alpaca?"Paper credentials saved · account check still needed":"Add Alpaca Paper key ID and secret in Connect API"};
      } else next.ai={ok:false,detail:`Integration status: ${failureReason(integrations,"unavailable")}`};
      if(crypto.status==="fulfilled") {
        const running=crypto.value?.running===true;
        next.crypto={ok:true,detail:running?"Enabled · simulated $100 account":"Stopped · simulated $100 account"};
      } else next.crypto={ok:false,detail:`Paper engine status: ${failureReason(crypto,"unavailable")}`};
      if(safety.status==="fulfilled") {
        const stopped=safety.value?.emergency_stopped===true;
        next.safety={ok:!stopped,detail:stopped?"Emergency stop is engaged":"Emergency stop is clear"};
      } else next.safety={ok:false,detail:`Safety latch: ${failureReason(safety,"unavailable")} · trading remains unverified`};
      if(stock.status==="fulfilled") next.alpaca={ok:next.alpaca.ok,detail:`${stock.value?.enabled?"Scanner enabled":"Scanner stopped"} · 110 US stocks / ETFs · ${next.alpaca.detail}`};
      else next.alpaca={ok:next.alpaca.ok,detail:`Stock scanner status: ${failureReason(stock,"unavailable")} · ${next.alpaca.detail}`};
      S({...next,updated:new Date().toLocaleTimeString()});
      E([integrations,crypto,safety,stock].some(value=>value.status==="rejected")?"Some status checks are unavailable. The individual cards now show the returned error; refresh to retry.":"");
    } finally {
      B(false);
    }
  },[]);
  useEffect(()=>{void refresh();const timer=window.setInterval(()=>void refresh(),45000);return()=>window.clearInterval(timer)},[refresh]);
  const jump=(id:string)=>document.getElementById(id)?.scrollIntoView({behavior:"smooth",block:"start"});
  const cards=[
    {icon:Sparkles,title:"Shared AI",...state.ai,action:()=>onNavigate("Connect API"),label:"Configure"},
    {icon:Activity,title:"Crypto · 50 markets",...state.crypto,action:()=>jump("crypto-paper-engine"),label:"Open engine"},
    {icon:Bot,title:"Stocks · Alpaca Paper",...state.alpaca,action:()=>jump("alpaca-paper-workspace"),label:"Open stock desk"},
    {icon:ShieldCheck,title:"Safety latch",...state.safety,action:()=>jump("crypto-paper-engine"),label:"Review safety"},
  ];
  return <section className="ox-trading-overview" aria-labelledby="ox-overview-title">
    <div className="ox-overview-top"><div><span className="ox-overline">OMONUX TRADING DESK · PAPER TESTING</span><h3 id="ox-overview-title">Your markets, AI and safety at a glance</h3><p>One shared AI configuration powers the 12-agent council. The crypto engine and Alpaca stock scanner stay separate paper accounts.</p></div><button className="secondary" onClick={()=>void refresh()} disabled={busy}><RefreshCw size={14} className={busy?"ox-spin":""}/>{busy?"Checking…":"Refresh status"}</button></div>
    <div className="ox-overview-cards">{cards.map(({icon:Icon,title,ok,detail,action,label})=><article className="ox-overview-card" key={title}><div className="ox-card-title"><span><Icon size={16}/>{title}</span><i className={ok?"is-ready":"is-waiting"}>{ok?"READY":"CHECK"}</i></div><p>{detail}</p><button onClick={action}>{label}<ArrowUpRight size={13}/></button></article>)}</div>
    {error&&<p className="ox-overview-error" role="status">{error}</p>}
    <div className="ox-overview-nav" aria-label="Trading desk sections"><button onClick={()=>jump("crypto-market-scanner")}><span>01</span> Scan crypto markets <ArrowDown size={13}/></button><button onClick={()=>jump("alpaca-paper-workspace")}><span>02</span> Review stocks and AI decisions <ArrowDown size={13}/></button><button onClick={()=>jump("omx-agent-council")}><span>03</span> Run the 12-agent council <ArrowDown size={13}/></button><small>{state.updated?`Last checked ${state.updated}`:"Checking connected services…"}</small></div>
    <div className="ox-paper-notice"><ShieldCheck size={15}/> PAPER TESTING ONLY. Alpaca orders route to Alpaca Paper; crypto uses OmonuX's local simulation. This does not connect Forex to Alpaca or enable live-money orders.</div>
  </section>;
}
