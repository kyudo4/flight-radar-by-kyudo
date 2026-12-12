import { createClient } from 'https://esm.sh/@supabase/supabase-js@2.110.9';

// Only a fresh single-use ticket issued by the database can request a dispatch.
// The caller cannot select a repository, branch, workflow or input.
Deno.serve(async req => {
  if (req.method !== 'POST') return new Response(null,{status:405});
  const body = await req.json().catch(()=>null);
  if (!/^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(body?.ticket || ''))
    return new Response(null,{status:403});
  const db = createClient(Deno.env.get('SUPABASE_URL')!,Deno.env.get('SUPABASE_SERVICE_ROLE_KEY')!,
    {auth:{persistSession:false,autoRefreshToken:false}});
  const token = Deno.env.get('GITHUB_ACTIONS_TOKEN');
  if (!token) return new Response(null,{status:503});
  const {data: action,error}=await db.rpc('consume_radar_tick',{p_ticket:body.ticket});
  if (error || !action) return new Response(null,{status:error?503:403});
  if (action==='idle') return new Response(null,{status:204});
  const repo=Deno.env.get('GITHUB_REPOSITORY') || 'kyudo4/flight-radar-by-kyudo';
  const file=action==='scan'?'scan.yml':'telegram-delivery.yml';
  const response=await fetch(`https://api.github.com/repos/${repo}/actions/workflows/${file}/dispatches`,{
    method:'POST',headers:{Authorization:'Bearer '+token,Accept:'application/vnd.github+json','Content-Type':'application/json'},
    body:JSON.stringify({ref:'main',inputs:action==='scan'?{watchdog:'true'}:{}}),
    signal:AbortSignal.timeout(15000)
  });
  if (!response.ok) console.error('Radar dispatch',action,response.status);
  return new Response(null,{status:response.ok?204:502});
});
