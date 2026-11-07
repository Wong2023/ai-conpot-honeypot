"""Generate isolated simulator qualification episodes; never train a model."""
from pathlib import Path
import hashlib
import json
import shutil
import time
import sys
from toolchain import ROOT, invoke

BUILD = ROOT/'runs/build'


def run(name, schedule=None, stop=18000, refined=False, stock=False):
    directory = ROOT/'runs'/name
    directory.mkdir(parents=True,exist_ok=True)
    if (directory/'result.csv').exists():
        raise RuntimeError(f'Refusing to replace evidence {name}')
    model = 'StockBoiler' if stock else 'BoilerExperiment'
    for binary in BUILD.glob(model+'_Jac*.bin'):
        shutil.copy2(binary,directory/binary.name)
    if schedule is not None:
        table = '#1\ndouble controls(%d,3)\n' % len(schedule)
        table += '\n'.join(' '.join(str(value) for value in row) for row in schedule)+'\n'
        (directory/'controls.txt').write_text(table,encoding='ascii')
    args = [BUILD/(model+'.exe'), '-f='+str(BUILD/(model+'_init.xml')),
            '-r='+str(directory/'result.csv'), '-s=dassl',
            '-startTime=0',f'-stopTime={stop}','-stepSize=1',
            f'-tolerance={1e-8 if refined else 1e-7}',
            '-maxStepSize='+('1' if refined else '2'), '-lv=LOG_STATS',
            '-variableFilter=time|q_F|Y_Valve|T_S|p_S|qm_S|V_l|(plant[.])?(controller[.](x|y|u)|limiter[.]y|evaporator[.](U|m|p|V_l|V_v|q_F|qm_W|qm_S|h_W|h_S|h_v|h_l|T|rho_v|rho_l)|pump[.]h|q_F_Tab[.]y|Y_Valve_Tab[.]y)']
    manifest = {'name':name,'model':model,'schedule':schedule,'stop':stop,'refined':refined,
                'args':[str(a) for a in args],'solver':'dassl','output_step_seconds':1,
                'maximum_internal_step_seconds':1 if refined else 2,
                'tolerance':1e-8 if refined else 1e-7,
                'started_utc':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())}
    begin = time.monotonic()
    code = invoke(args,directory,directory/'simulation.log',300)
    manifest.update(exit_code=code,wall_seconds=time.monotonic()-begin)
    result = directory/'result.csv'
    if result.exists():
        manifest.update(bytes=result.stat().st_size,sha256=hashlib.sha256(result.read_bytes()).hexdigest())
    (directory/'run.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    print(json.dumps({k:manifest[k] for k in ['name','exit_code','wall_seconds']}),flush=True)
    if code:
        print((directory/'simulation.log').read_text(errors='replace')[-4000:])
        raise RuntimeError(f'{name} simulation failed')
    return manifest


if __name__ == '__main__':
    stage = sys.argv[1]
    if stage == 'baseline':
        run('stock',stop=5400,stock=True)
        run('stock_repeat',stop=5400,stock=True)
        run('wrapper_stock',[[0,400,1]],stop=5400)
        run('center',[[0,400,1],[5400,360,.9]],stop=18000)
    elif stage == 'steps':
        for name, fuel, valve in [('fuel_up',400,.9),('fuel_down',320,.9),
                                 ('valve_up',360,1),('valve_down',360,.8),
                                 ('joint_high',400,.8),('joint_low',320,1)]:
            schedule = [[0,400,1],[5400,360,.9],[9000,fuel,valve],[12600,360,.9]]
            run(name,schedule)
            run(name+'_refined',schedule,refined=True)
        run('center_refined',[[0,400,1],[5400,360,.9]],refined=True)
    elif stage == 'mixed':
        import random
        for seed in [4101,4102,4103]:
            rng = random.Random(seed)
            combinations = [(f,v) for f in [320,360,400] for v in [.8,.9,1]] * 3
            rng.shuffle(combinations)
            schedule = [[0,400,1],[5400,360,.9]]
            instant = 9000
            for fuel,valve in combinations:
                schedule.append([instant,fuel,valve])
                instant += rng.choice([120,300,600,900])
            schedule.append([instant,360,.9])
            run(f'mixed_{seed}',schedule,stop=instant+3600)
            run(f'mixed_{seed}_refined',schedule,stop=instant+3600,refined=True)
        run('energy_center',[[0,400,1],[5400,360,.9]],stop=18000,refined=True)
    else:
        raise ValueError(stage)
