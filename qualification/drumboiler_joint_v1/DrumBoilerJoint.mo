within;
model DrumBoilerJoint
  "Pinned drum physics with sampled control and separate reported measurements"
  import Modelica.Units.Conversions;
  parameter Real warmup = 9000;
  parameter Real decisionPeriod = 15;
  parameter String scheduleFile = "controls.txt";
  parameter Real kp[3] = {10, 2, 0.0015};
  parameter Real ki[3] = {10/120, 0.005, 0.00002};
  parameter Real lower[3] = {0, 200, 0.5};
  parameter Real upper[3] = {400, 440, 1};

  Modelica.Fluid.Examples.DrumBoiler.BaseClasses.EquilibriumDrumBoiler evaporator(
    m_D=300e3, cp_D=500, V_t=100, V_l_start=67,
    redeclare package Medium = Modelica.Media.Water.StandardWater,
    energyDynamics=Modelica.Fluid.Types.Dynamics.FixedInitial,
    massDynamics=Modelica.Fluid.Types.Dynamics.FixedInitial, p_start=100000);
  Modelica.Thermal.HeatTransfer.Sources.PrescribedHeatFlow furnace;
  Modelica.Fluid.Sources.FixedBoundary sink(nPorts=1, p=50000, T=500,
    redeclare package Medium = Modelica.Media.Water.StandardWaterOnePhase);
  Modelica.Fluid.Sources.MassFlowSource_h pump(nPorts=1, h=5e5,
    use_m_flow_in=true, redeclare package Medium = Modelica.Media.Water.StandardWater);
  Modelica.Fluid.Sensors.MassFlowRate massFlowRate(
    redeclare package Medium = Modelica.Media.Water.StandardWater);
  Modelica.Fluid.Sensors.Temperature steamTemperature(
    redeclare package Medium = Modelica.Media.Water.StandardWater);
  Modelica.Fluid.Valves.ValveLinear steamValve(dp_nominal=9000000,
    m_flow_nominal=180, redeclare package Medium = Modelica.Media.Water.StandardWater);
  Modelica.Blocks.Continuous.PI startupController(T=120, k=10,
    initType=Modelica.Blocks.Types.Init.InitialState);
  Modelica.Blocks.Sources.CombiTimeTable schedule(tableOnFile=true,
    tableName="controls", fileName=scheduleFile, columns=2:19,
    smoothness=Modelica.Blocks.Types.Smoothness.ConstantSegments,
    extrapolation=Modelica.Blocks.Types.Extrapolation.HoldLastPoint);
  inner Modelica.Fluid.System system;

  Real actual[4] "Drum Celsius, bar, liquid m3, steam kg/s";
  Real reported[4];
  Real startupFeed;
  Real effective[3] "Feed kg/s, furnace MW, steam valve fraction";
  Real diagnosticSteamTemperature = steamTemperature.T - 273.15;
  Real target[3] = schedule.y[8:10];
  Real manual[3] = schedule.y[5:7];
  Boolean requestedAuto[3] = {schedule.y[i+1] > 0.5 for i in 1:3};
  Boolean overrideActive[4] = {schedule.y[i+10] > 0.5 for i in 1:4};
  Real overrideValue[4] = schedule.y[15:18];
  Integer eventId = integer(schedule.y[1] + 0.5);
  discrete Integer decisionIndex(start=0, fixed=true);
  discrete Real decisionTime(start=0, fixed=true);
  discrete Real elapsedPrevious(start=0, fixed=true);
  discrete Real basisActual[4](each start=0, each fixed=true);
  discrete Real basisReported[4](each start=0, each fixed=true);
  discrete Real basisCommand[3](each start=0, each fixed=true);
  discrete Real basisIntegral[3](each start=0, each fixed=true);
  discrete Real basisError[3](each start=0, each fixed=true);
  discrete Boolean basisAuto[3](each start=true, each fixed=true);
  discrete Real command[3](start={160,360,0.9}, each fixed=true);
  discrete Real integral[3](start={160,360,0.9}, each fixed=true);
  discrete Real error[3](each start=0, each fixed=true);
  discrete Boolean autoMode[3](each start=true, each fixed=true);
  discrete Real unrestricted[3](each start=0, each fixed=true);
  discrete Boolean canIntegrate[3](each start=false, each fixed=true);
equation
  connect(furnace.port, evaporator.heatPort);
  connect(pump.ports[1], evaporator.port_a);
  connect(evaporator.port_b, massFlowRate.port_a);
  connect(massFlowRate.port_b, steamValve.port_a);
  connect(steamValve.port_b, sink.ports[1]);
  connect(steamTemperature.port, massFlowRate.port_a);
  startupController.u = 67 - evaporator.V;
  startupFeed = min(500, max(0, startupController.y));
  effective[1] = if time < warmup then startupFeed else command[1];
  effective[2] = if time < 3600 then 400*time/3600 else
    if time < 5400 then 400 else if time < warmup then 360 else command[2];
  effective[3] = if time < 900 then time/900 else
    if time < 5400 then 1 else if time < warmup then 0.9 else command[3];
  pump.m_flow_in = effective[1];
  furnace.Q_flow = effective[2]*1e6;
  steamValve.opening = effective[3];
  actual = {evaporator.T - 273.15, evaporator.p*1e-5,
    evaporator.V, massFlowRate.m_flow};
  for i in 1:4 loop
    reported[i] = if overrideActive[i] then overrideValue[i] else actual[i];
  end for;
algorithm
  when {sample(warmup, decisionPeriod), change(eventId)} then
    if time >= warmup then
      decisionIndex := pre(decisionIndex) + 1;
      decisionTime := time;
      elapsedPrevious := if pre(decisionIndex) == 0 then 0 else time-pre(decisionTime);
      // Scalar pre references preserve previous values in the pinned compiler.
      basisActual := {pre(actual[1]), pre(actual[2]), pre(actual[3]), pre(actual[4])};
      for i in 1:4 loop
        basisReported[i] := if overrideActive[i] then overrideValue[i] else basisActual[i];
      end for;
      error := target - {basisReported[3], basisReported[2], basisReported[4]};
      basisCommand := if pre(decisionIndex) == 0 then {startupFeed,360,0.9} else {pre(command[1]), pre(command[2]), pre(command[3])};
      basisIntegral := if pre(decisionIndex) == 0 then basisCommand-kp.*error else {pre(integral[1]), pre(integral[2]), pre(integral[3])};
      basisError := if pre(decisionIndex) == 0 then error else {pre(error[1]), pre(error[2]), pre(error[3])};
      basisAuto := if pre(decisionIndex) == 0 then {true,true,true} else {pre(autoMode[1]), pre(autoMode[2]), pre(autoMode[3])};
      autoMode := requestedAuto;
      for i in 1:3 loop
        canIntegrate[i] := basisAuto[i] and not (
          (basisCommand[i] >= upper[i]-1e-9 and basisError[i] > 0) or
          (basisCommand[i] <= lower[i]+1e-9 and basisError[i] < 0));
        integral[i] := basisIntegral[i] + (if canIntegrate[i] then
          ki[i]*basisError[i]*elapsedPrevious else 0);
        if not autoMode[i] then
          command[i] := manual[i];
          integral[i] := command[i]-kp[i]*error[i];
          unrestricted[i] := command[i];
        else
          if not basisAuto[i] then
            integral[i] := basisCommand[i]-kp[i]*error[i];
          end if;
          unrestricted[i] := integral[i]+kp[i]*error[i];
          command[i] := min(upper[i], max(lower[i], unrestricted[i]));
        end if;
      end for;
    end if;
  end when;
  annotation(uses(Modelica(version="4.0.0")));
end DrumBoilerJoint;
