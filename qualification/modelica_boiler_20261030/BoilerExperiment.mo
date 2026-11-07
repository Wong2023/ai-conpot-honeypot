within;
model BoilerExperiment
  "Isolated scheduled-input wrapper; the upstream boiler is unchanged"
  Modelica.Fluid.Examples.DrumBoiler.DrumBoiler plant(use_inputs=true);
  Real q_F(unit="MW");
  Real Y_Valve;
  Real T_S(unit="degC") = plant.T_S;
  Real p_S(unit="bar") = plant.p_S;
  Real qm_S(unit="kg/s") = plant.qm_S;
  Real V_l(unit="m3") = plant.V_l;
  parameter String scheduleFile = "controls.txt";
  Modelica.Blocks.Sources.CombiTimeTable commands(
    tableOnFile=true,
    tableName="controls",
    fileName=scheduleFile,
    columns={2,3},
    smoothness=Modelica.Blocks.Types.Smoothness.ConstantSegments,
    extrapolation=Modelica.Blocks.Types.Extrapolation.HoldLastPoint);
equation
  plant.q_F = q_F;
  plant.Y_Valve = Y_Valve;
  q_F = if time < 3600 then 400*time/3600 else if time < 5400 then 400 else commands.y[1];
  Y_Valve = if time < 900 then time/900 else if time < 5400 then 1 else commands.y[2];
  annotation(uses(Modelica(version="4.0.0")));
end BoilerExperiment;
