"""Reported process image for the opt-in four-reading drum profile."""

HTML = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Drum boiler — process monitor</title><style>
:root{font:16px system-ui;color:#e8eff7;background:#101925}body{max-width:1100px;margin:40px auto;padding:0 24px}
h1{font-size:30px;margin:8px 0}h2{font-size:20px;margin-top:32px}.muted{color:#a6b7c9}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:16px}
.card{background:#1b2a3b;border:1px solid #32465b;border-radius:12px;padding:20px}
.value{font-size:28px;margin-top:12px;font-variant-numeric:tabular-nums}.label{color:#a6b7c9}
.mode{margin-top:8px;color:#91d5c0}#status{padding:16px 0;color:#c3d3e4}a{color:#9dc8ff}
</style><body><p class="muted">PROCESS MONITOR / DRUM BOILER</p><h1>Boiler operating state</h1>
<div id="status">Connecting…</div><div class="grid" id="readings"></div>
<h2>Controls</h2><div class="grid" id="controls"></div>
<h2>Setpoints</h2><div class="grid" id="targets"></div>
<p class="muted">Control values and modes are shared across Modbus and S7. Readings show the current process image.</p>
<p><a href="/api/events">Event journal</a> · <a href="/api/ai_metrics">Model telemetry</a></p>
<script>
const names={temperature_C:['Drum temperature','°C'],pressure_bar:['Pressure','bar'],water_volume_m3:['Liquid volume','m³'],steam_flow_kg_s:['Steam flow','kg/s'],feedwater_kg_s:['Feedwater','kg/s'],heat_MW:['Heater power','MW'],steam_valve_fraction:['Steam valve','fraction']};
function cards(id,values,modes){const parent=document.getElementById(id);parent.replaceChildren();for(const [key,value] of Object.entries(values)){const card=document.createElement('div');card.className='card';const label=document.createElement('div');label.className='label';label.textContent=names[key][0];const number=document.createElement('div');number.className='value';number.textContent=Number(value).toFixed(key==='steam_valve_fraction'?3:2)+' '+names[key][1];card.append(label,number);if(modes){const mode=document.createElement('div');mode.className='mode';mode.textContent=modes[key];card.append(mode)}parent.append(card)}}
async function refresh(){try{const r=await fetch('/api/state',{cache:'no-store'});if(!r.ok)throw Error();const s=await r.json();cards('readings',s.reported);cards('controls',s.commands,s.modes);cards('targets',s.setpoints);document.getElementById('status').textContent='Simulation '+s.simulation.time.toFixed(1)+' s · '+s.simulation.status+' · sample age '+s.simulation.age_seconds.toFixed(1)+' s';}catch(e){document.getElementById('status').textContent='Process connection unavailable';}}
refresh();setInterval(refresh,2000);
</script></body></html>"""
