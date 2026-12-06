model Model3_ThreeChillersPumps_PID 
  "Three heterogeneous chillers and pumps with hospital-standard split-range control and pump cubic-surge suppression"

  replaceable package Medium = Buildings.Media.Water 
    "Water medium used by all hydronic circuits";

  // ================= FMI 2.0 跨平台输入/输出引脚定义 =================
  input Boolean u_chi_on[3]={true,true,true} 
    "Chiller enable commands (true=ON, false=OFF)";
  input Modelica.Units.SI.Temperature u_chi_TSet[3]={279.15,279.15,279.15} 
    "Chiller leaving chilled water setpoints (K)";
  input Real u_chp_speed[3](each min=0.2, each max=1.0)={0.35,0.35,0.35} 
    "Chilled water pump speed ratios (0.2 to 1.0)";
  input Modelica.Units.SI.Power u_S_ch=0 "TES charging command (W)";
  input Modelica.Units.SI.Power u_S_dis=0 "TES discharging command (W)";
  input Modelica.Units.SI.Temperature u_TRoomSet=299.15 
    "Space temperature setpoint (K; 18 to 26 degC)";
  input Modelica.Units.SI.HeatFlowRate u_Q_int_conv=250000
    "Convective internal gain from people/lights/equipment (W)";
  input Modelica.Units.SI.HeatFlowRate u_Q_int_rad=300000
    "Radiative internal gain from people/lights/equipment (W)";

  output Real y_SOC=SOC "Stored energy fraction (0 to 1)";
  output Modelica.Units.SI.Energy y_E_tes=E_tes "Stored cooling energy (J)";
  output Modelica.Units.SI.Power y_Psys=P_sys "Electrical power, chillers and six pumps (W)";
  output Modelica.Units.SI.Power y_Pchi[3]={chi1.P,chi2.P,chi3.P};
  output Modelica.Units.SI.Power y_Pchp[3]={mov_chp1.P,mov_chp2.P,mov_chp3.P};
  output Modelica.Units.SI.Power y_Pctp[3]={mov_ctp1.P,mov_ctp2.P,mov_ctp3.P};
  output Modelica.Units.SI.Temperature y_TRoom=theZon.TAir;
  output Modelica.Units.SI.Temperature y_TSupCHW=senTSupCHW.T;
  output Modelica.Units.SI.Temperature y_TReturn=T_return;
  output Modelica.Units.SI.HeatFlowRate y_Q_cool=Q_cool "Terminal cooling delivered to room (W)";
  output Modelica.Units.SI.Temperature y_TOutdoor=weaDat.weaBus.TDryBul;
  output Modelica.Units.SI.Power y_S_ch=S_ch;
  output Modelica.Units.SI.Power y_S_dis=S_dis;
  output Modelica.Units.SI.HeatFlowRate y_Q_plant=cooCoi.Q_flow;
  output Modelica.Units.SI.HeatFlowRate y_Q_balance_error=Q_balance_error;
  output Modelica.Units.SI.HeatFlowRate y_Q_tes_spill=Q_tes_spill;
  output Modelica.Units.SI.PressureDifference y_dpCHW=senDpCHW.p_rel;
  output Modelica.Units.SI.Energy y_Eelectric=E_electric 
    "Integral of P_sys since FMU initialization (J)";

  // ================= 1. 冷站设备额定参数 =================
  parameter Modelica.Units.SI.MassFlowRate mConBig_flow_nominal=105.0 
    "Nominal condenser-water flow rate of each large chiller";
  parameter Modelica.Units.SI.MassFlowRate mConSmall_flow_nominal=43.0 
    "Nominal condenser-water flow rate of the small chiller";
  parameter Modelica.Units.SI.MassFlowRate mEvaBig_flow_nominal=75.5 
    "Nominal chilled-water flow rate of each large chiller";
  parameter Modelica.Units.SI.MassFlowRate mEvaSmall_flow_nominal=30.8 
    "Nominal chilled-water flow rate of the small chiller";
  final parameter Modelica.Units.SI.MassFlowRate mCHW_flow_nominal= 
    2*mEvaBig_flow_nominal + mEvaSmall_flow_nominal 
    "Total nominal chilled-water flow rate";
  parameter Modelica.Units.SI.MassFlowRate mPumBig_flow_nominal=91.67 
    "Nominal chilled-water flow rate of each large pump";
  parameter Modelica.Units.SI.MassFlowRate mPumSmall_flow_nominal=37.78 
    "Nominal chilled-water flow rate of the small pump";
  final parameter Modelica.Units.SI.MassFlowRate mPumHea_flow_nominal= 
    2*mPumBig_flow_nominal + mPumSmall_flow_nominal 
    "Pump-header nominal flow rate (221.2 kg/s)";
  parameter Modelica.Units.SI.HeatFlowRate Q_cool_max=4500000 
    "Terminal reference cooling capacity (4.5 MW)";
  parameter Modelica.Units.SI.MassFlowRate mCHW_flow_small=0.01 
    "Small positive flow for numerical regularization";

  // ================= 2. 依据国家设计手册核算的冰蓄冷物理参数 =================
  parameter Modelica.Units.SI.Energy E_tes_max = 3650 * 3.6e6 
    "National-standard effective TES capacity (3650 kWh = 13.14 GJ)";
  parameter Modelica.Units.SI.Power S_ch_max = 500000 
    "Standard nighttime ice-making power limit (500 kW, cf=0.65)";
  parameter Modelica.Units.SI.Power S_dis_max = 700000 
    "Standard daytime ice-melting power limit (700 kW peak shaving)";
  parameter Real eta_ch = 0.95 "Ice-making charging efficiency";
  parameter Real eta_dis = 0.92 "Ice-melting discharging efficiency";

  // 储能与热工变量声明
  Modelica.Units.SI.Energy E_tes(start=0.3*E_tes_max, fixed=true, min=0, max=E_tes_max) 
    "Stored thermal energy in ice tank (Joules)";
  Real SOC(min=0, max=1.0) "State of Charge of ice storage (0 to 1)";
  Modelica.Units.SI.Power S_ch "Actual instantaneous charging power (W)";
  Modelica.Units.SI.Power S_dis "Actual instantaneous discharging power (W)";
  Modelica.Units.SI.HeatFlowRate Q_plant_net "Net thermal load demanded from chiller plant (W)";
  Modelica.Units.SI.HeatFlowRate Q_tes_spill "Unused TES cooling when discharge exceeds terminal load (W)";
  Modelica.Units.SI.Power P_sys "Sum of chiller, CHW pump and condenser pump electrical powers";
  Modelica.Units.SI.Energy E_electric(start=0, fixed=true) "Integrated electrical energy (J)";

  // 控制与分程调节中间变量
  Real u_cool(min=0.0, max=1.0) "Master normalized cooling demand from room PI controller";
  Real y_fan "Normalized fan speed command (primary control variable)";
  Real y_valve "Normalized cooling valve command (secondary control variable)";
  Modelica.Units.SI.HeatFlowRate Q_cool "Actual heat transferred from room to water";
  Modelica.Units.SI.HeatFlowRate Q_cool_potential "Fan-dependent cooling potential";
  Modelica.Units.SI.HeatFlowRate Q_cool_set "Valve-modulated cooling request";
  Modelica.Units.SI.HeatFlowRate Q_water_limit "Maximum water-side heat transfer limit";
  Modelica.Units.SI.HeatFlowRate Q_balance_error "Water/terminal/TES heat balance residual (W)";
  Modelica.Units.SI.Temperature T_return "Dynamically calculated return water temperature";
  Modelica.Units.SI.MassFlowRate m_chw "Measured chilled-water mass flow rate";
  Modelica.Units.SI.MassFlowRate m_chw_safe "Regularized positive denominator";

  inner Modelica.Fluid.System system(
    energyDynamics=Modelica.Fluid.Types.Dynamics.SteadyState) 
    annotation (Placement(transformation(extent={{-390,250},{-370,270}})));

  // ---------------------------------------------------------------------------
  // 气象与 3.5 万平米标准医疗办公综合体 (初温 26°C 平稳起步)
  // ---------------------------------------------------------------------------
  Buildings.BoundaryConditions.WeatherData.ReaderTMY3 weaDat(
    filNam="WeatherRoom/CHN_ZJ_Hangzhou.584570_2016.mos") 
    annotation (Placement(transformation(extent={{-390,190},{-370,210}})));

  Modelica.Thermal.HeatTransfer.Sources.PrescribedTemperature T_out 
    annotation (Placement(transformation(extent={{-340,190},{-320,210}})));

  Modelica.Thermal.HeatTransfer.Sources.FixedTemperature T_ground(T=295.15) 
    annotation (Placement(transformation(extent={{-340,120},{-320,140}})));

  Buildings.ThermalZones.ReducedOrder.RC.FourElements theZon(
    redeclare package Medium = Buildings.Media.Air, 
    VAir=120000, 
    nOrientations=4, 
    hRad=5.0, 
    AWin={400,800,400,250}, 
    ATransparent={400,800,400,250}, 
    gWin=0.4, 
    RWin=0.001, 
    hConWin=2.7, 
    ratioWinConRad=0.05, 
    AExt={1200,1800,1200,1200}, 
    hConExt=2.7, 
    nExt=1, 
    RExt={0.0002}, 
    RExtRem=0.0001, 
    CExt={2.5e8}, 
    AInt=25000, 
    hConInt=2.7, 
    nInt=1, 
    RInt={0.0001}, 
    CInt={1.2e9}, 
    AFloor=35000, 
    hConFloor=2.7, 
    nFloor=1, 
    RFloor={0.00005}, 
    RFloorRem=0.00005, 
    CFloor={4.5e9}, 
    ARoof=3500, 
    hConRoof=2.7, 
    nRoof=1, 
    RRoof={0.0004}, 
    RRoofRem=0.0002, 
    CRoof={2.5e8}, 
    T_start=299.15, 
    energyDynamics=Modelica.Fluid.Types.Dynamics.FixedInitial) 
    annotation (Placement(transformation(extent={{-280,150},{-230,190}})));

  // 【改进 1】设定值一阶惯性平滑滤波（消除 Python 跨步温控阶跃冲击）
  Modelica.Blocks.Continuous.FirstOrder filterTRoomSet(
    k=1, 
    T=600, 
    initType=Modelica.Blocks.Types.Init.InitialOutput, 
    y_start=299.15) 
    "Smooth room temperature setpoint filter to prevent step shocks" 
    annotation (Placement(transformation(extent={{-240,240},{-220,260}})));

  // 【改进 2】空间主温控 PI 控制器（输出虚拟归一化冷量需求 u_cool）
  Buildings.Controls.Continuous.LimPID pidRoom(
    controllerType=Modelica.Blocks.Types.SimpleController.PI, 
    k=0.25, 
    Ti=450, 
    initType=Modelica.Blocks.Types.Init.InitialOutput, 
    y_start=0.35, 
    yMin=0.0, 
    yMax=1.0, 
    reverseActing=false) 
    "Master controller generating normalized cooling demand u_cool (0 to 1)" 
    annotation (Placement(transformation(extent={{-190,200},{-170,220}})));

  Modelica.Thermal.HeatTransfer.Sources.PrescribedHeatFlow heatSink 
    "Controlled convective cooling extraction from room air" 
    annotation (Placement(transformation(extent={{-220,120},{-200,140}})));



  // External sensible internal gains; defaults allow standalone execution.
  Modelica.Thermal.HeatTransfer.Sources.PrescribedHeatFlow heatSource_Conv
    "Controlled convective heat flow directly into room air"
    annotation (Placement(transformation(extent={{-260,110},{-240,130}})));

  Modelica.Thermal.HeatTransfer.Sources.PrescribedHeatFlow heatSource_Rad
    "Controlled radiative heat flow into walls and floor"
    annotation (Placement(transformation(origin={-260,230}, extent={{-10,-10},{10,10}})));

  // ---------------------------------------------------------------------------
  // 冷却水回路 1, 2, 3 (测温套管惯性 + 变频升速限制，抑制三次方功率暴击)
  // ---------------------------------------------------------------------------
  Buildings.Fluid.HeatExchangers.CoolingTowers.YorkCalc york1(
    redeclare package Medium = Medium, 
    dat(
      Q_flow_nominal=-mConBig_flow_nominal*Medium.cp_const*(308.15 - 303.15), 
      TCooIn_nominal=308.15, 
      TCooOut_nominal=303.15, 
      dp_nominal=25000), 
    energyDynamics=Modelica.Fluid.Types.Dynamics.SteadyState) 
    annotation (Placement(transformation(extent={{-360,40},{-330,70}})));

  // 【改进 3】冷却水泵：开启 60 秒变频升速限制，抑制功率尖峰
  Buildings.Fluid.Movers.SpeedControlled_y mov_ctp1(
    redeclare package Medium = Medium, 
    energyDynamics=Modelica.Fluid.Types.Dynamics.SteadyState, 
    use_riseTime=true, 
    riseTime=60.0, 
    y_start=0.25, 
    per(
      pressure(
        V_flow={0,0.105,0.210}, 
        dp={400000,200000,0}))) 
    annotation (Placement(transformation(extent={{-300,42},{-280,62}})));

  Buildings.Fluid.Storage.ExpansionVessel expCon1(
    redeclare package Medium = Medium, 
    V_start=0.5, 
    p_start=200000) 
    annotation (Placement(transformation(extent={{-310,75},{-290,95}})));

  // 【改进 4】温度传感器赋予测温套管物理惯性 tau=15.0s，滤除微元数值毛刺
  Buildings.Fluid.Sensors.TemperatureTwoPort senTConIn1(
    redeclare package Medium = Medium, 
    m_flow_nominal=mConBig_flow_nominal, 
    tau=15.0) 
    annotation (Placement(transformation(extent={{-260,42},{-240,62}})));

  Buildings.Fluid.Sensors.TemperatureTwoPort senTConOut1(
    redeclare package Medium = Medium, 
    m_flow_nominal=mConBig_flow_nominal, 
    tau=15.0) 
    annotation (Placement(transformation(extent={{-190,82},{-210,102}})));

  Buildings.Fluid.HeatExchangers.CoolingTowers.YorkCalc york2(
    redeclare package Medium = Medium, 
    dat(
      Q_flow_nominal=-mConBig_flow_nominal*Medium.cp_const*(308.15 - 303.15), 
      TCooIn_nominal=308.15, 
      TCooOut_nominal=303.15, 
      dp_nominal=25000), 
    energyDynamics=Modelica.Fluid.Types.Dynamics.SteadyState) 
    annotation (Placement(transformation(extent={{-360,-40},{-330,-10}})));

  Buildings.Fluid.Movers.SpeedControlled_y mov_ctp2(
    redeclare package Medium = Medium, 
    energyDynamics=Modelica.Fluid.Types.Dynamics.SteadyState, 
    use_riseTime=true, 
    riseTime=60.0, 
    y_start=0.25, 
    per(
      pressure(
        V_flow={0,0.105,0.210}, 
        dp={400000,200000,0}))) 
    annotation (Placement(transformation(extent={{-300,-38},{-280,-18}})));

  Buildings.Fluid.Storage.ExpansionVessel expCon2(
    redeclare package Medium = Medium, 
    V_start=0.5, 
    p_start=200000) 
    annotation (Placement(transformation(extent={{-310,-5},{-290,15}})));

  Buildings.Fluid.Sensors.TemperatureTwoPort senTConIn2(
    redeclare package Medium = Medium, 
    m_flow_nominal=mConBig_flow_nominal, 
    tau=15.0) 
    annotation (Placement(transformation(extent={{-260,-38},{-240,-18}})));

  Buildings.Fluid.Sensors.TemperatureTwoPort senTConOut2(
    redeclare package Medium = Medium, 
    m_flow_nominal=mConBig_flow_nominal, 
    tau=15.0) 
    annotation (Placement(transformation(extent={{-190,2},{-210,22}})));

  Buildings.Fluid.HeatExchangers.CoolingTowers.YorkCalc york3(
    redeclare package Medium = Medium, 
    dat(
      Q_flow_nominal=-mConSmall_flow_nominal*Medium.cp_const*(308.15 - 303.15), 
      TCooIn_nominal=308.15, 
      TCooOut_nominal=303.15, 
      dp_nominal=25000), 
    energyDynamics=Modelica.Fluid.Types.Dynamics.SteadyState) 
    annotation (Placement(transformation(extent={{-360,-120},{-330,-90}})));

  Buildings.Fluid.Movers.SpeedControlled_y mov_ctp3(
    redeclare package Medium = Medium, 
    energyDynamics=Modelica.Fluid.Types.Dynamics.SteadyState, 
    use_riseTime=true, 
    riseTime=60.0, 
    y_start=0.25, 
    per(
      pressure(
        V_flow={0,0.043,0.086}, 
        dp={400000,200000,0}))) 
    annotation (Placement(transformation(extent={{-300,-118},{-280,-98}})));

  Buildings.Fluid.Storage.ExpansionVessel expCon3(
    redeclare package Medium = Medium, 
    V_start=0.5, 
    p_start=200000) 
    annotation (Placement(transformation(extent={{-310,-85},{-290,-65}})));

  Buildings.Fluid.Sensors.TemperatureTwoPort senTConIn3(
    redeclare package Medium = Medium, 
    m_flow_nominal=mConSmall_flow_nominal, 
    tau=15.0) 
    annotation (Placement(transformation(extent={{-260,-118},{-240,-98}})));

  Buildings.Fluid.Sensors.TemperatureTwoPort senTConOut3(
    redeclare package Medium = Medium, 
    m_flow_nominal=mConSmall_flow_nominal, 
    tau=15.0) 
    annotation (Placement(transformation(extent={{-190,-78},{-210,-58}})));

  // ---------------------------------------------------------------------------
  // 3 台异构冷水机组 (2 台 1758 kW 离心机 + 1 台 717 kW 双工况螺杆机)
  // ---------------------------------------------------------------------------
  Buildings.Fluid.Chillers.ElectricEIR chi1(
    redeclare package Medium1 = Medium, 
    redeclare package Medium2 = Medium, 
    energyDynamics=Modelica.Fluid.Types.Dynamics.SteadyState, 
    dp1_nominal=30000, 
    dp2_nominal=30000, 
    per=Buildings.Fluid.Chillers.Data.ElectricEIR.DOE_2_Centrifugal_5_50COP(
      QEva_flow_nominal=-1758000, 
      COP_nominal=5.4427, 
      mEva_flow_nominal=mEvaBig_flow_nominal, 
      mCon_flow_nominal=mConBig_flow_nominal)) 
    annotation (Placement(transformation(extent={{-220,38},{-180,72}})));

  Buildings.Fluid.Chillers.ElectricEIR chi2(
    redeclare package Medium1 = Medium, 
    redeclare package Medium2 = Medium, 
    energyDynamics=Modelica.Fluid.Types.Dynamics.SteadyState, 
    dp1_nominal=30000, 
    dp2_nominal=30000, 
    per=Buildings.Fluid.Chillers.Data.ElectricEIR.DOE_2_Centrifugal_5_50COP(
      QEva_flow_nominal=-1758000, 
      COP_nominal=5.4427, 
      mEva_flow_nominal=mEvaBig_flow_nominal, 
      mCon_flow_nominal=mConBig_flow_nominal)) 
    annotation (Placement(transformation(extent={{-220,-42},{-180,-8}})));

  Buildings.Fluid.Chillers.ElectricEIR chi3(
    redeclare package Medium1 = Medium, 
    redeclare package Medium2 = Medium, 
    energyDynamics=Modelica.Fluid.Types.Dynamics.SteadyState, 
    dp1_nominal=30000, 
    dp2_nominal=30000, 
    per=Buildings.Fluid.Chillers.Data.ElectricEIR.DOE_2_Centrifugal_5_50COP(
      QEva_flow_nominal=-717000, 
      COP_nominal=5.736, 
      mEva_flow_nominal=mEvaSmall_flow_nominal, 
      mCon_flow_nominal=mConSmall_flow_nominal)) 
    annotation (Placement(transformation(extent={{-220,-122},{-180,-88}})));

  // ---------------------------------------------------------------------------
  // 冷冻水“先并后串”管网 (集水总管 -> 3台泵并联 -> 中间联络总管 -> 3台机蒸发器并联 -> 供水总管)
  // ---------------------------------------------------------------------------
  Buildings.Fluid.FixedResistances.Junction jun_ret1(
    redeclare package Medium = Medium, 
    energyDynamics=Modelica.Fluid.Types.Dynamics.SteadyState, 
    m_flow_nominal={mPumHea_flow_nominal,-mPumBig_flow_nominal, 
      -(mPumBig_flow_nominal + mPumSmall_flow_nominal)}, 
    dp_nominal={1000,-1000,-1000}) 
    annotation (Placement(transformation(extent={{-70,40},{-50,60}})));

  Buildings.Fluid.FixedResistances.Junction jun_ret2(
    redeclare package Medium = Medium, 
    energyDynamics=Modelica.Fluid.Types.Dynamics.SteadyState, 
    m_flow_nominal={mPumBig_flow_nominal + mPumSmall_flow_nominal, 
      -mPumBig_flow_nominal,-mPumSmall_flow_nominal}, 
    dp_nominal={1000,-1000,-1000}) 
    annotation (Placement(transformation(extent={{-70,-20},{-50,0}})));

  // 【改进 5】冷冻变频泵：全面激活 riseTime=60s，压平 Python 离散步长造成的功率尖峰
  Buildings.Fluid.Movers.SpeedControlled_y mov_chp1(
    redeclare package Medium = Medium, 
    energyDynamics=Modelica.Fluid.Types.Dynamics.SteadyState, 
    use_riseTime=true, 
    riseTime=60.0, 
    y_start=0.30, 
    per(
      pressure(
        V_flow={0,0.09167,0.18334}, 
        dp={360000,180000,0}))) 
    annotation (Placement(transformation(extent={{-130,14},{-110,34}})));

  Buildings.Fluid.Movers.SpeedControlled_y mov_chp2(
    redeclare package Medium = Medium, 
    energyDynamics=Modelica.Fluid.Types.Dynamics.SteadyState, 
    use_riseTime=true, 
    riseTime=60.0, 
    y_start=0.30, 
    per(
      pressure(
        V_flow={0,0.09167,0.18334}, 
        dp={360000,180000,0}))) 
    annotation (Placement(transformation(extent={{-130,-36},{-110,-16}})));

  Buildings.Fluid.Movers.SpeedControlled_y mov_chp3(
    redeclare package Medium = Medium, 
    energyDynamics=Modelica.Fluid.Types.Dynamics.SteadyState, 
    use_riseTime=true, 
    riseTime=60.0, 
    y_start=0.30, 
    per(
      pressure(
        V_flow={0,0.03778,0.07556}, 
        dp={440000,220000,0}))) 
    annotation (Placement(transformation(extent={{-130,-86},{-110,-66}})));

  Buildings.Fluid.FixedResistances.Junction jun_pum_mrg1(
    redeclare package Medium = Medium, 
    energyDynamics=Modelica.Fluid.Types.Dynamics.SteadyState, 
    m_flow_nominal={mPumBig_flow_nominal,mPumBig_flow_nominal, 
      -2*mPumBig_flow_nominal}, 
    dp_nominal={1000,1000,-1000}) 
    annotation (Placement(transformation(extent={{-70,-110},{-50,-90}})));

  Buildings.Fluid.FixedResistances.Junction jun_pum_mrg2(
    redeclare package Medium = Medium, 
    energyDynamics=Modelica.Fluid.Types.Dynamics.SteadyState, 
    m_flow_nominal={2*mPumBig_flow_nominal,mPumSmall_flow_nominal, 
      -mPumHea_flow_nominal}, 
    dp_nominal={1000,1000,-1000}) 
    annotation (Placement(transformation(extent={{-10,-110},{10,-90}})));

  Buildings.Fluid.FixedResistances.Junction jun_chi_splt1(
    redeclare package Medium = Medium, 
    energyDynamics=Modelica.Fluid.Types.Dynamics.SteadyState, 
    m_flow_nominal={mCHW_flow_nominal,-mEvaBig_flow_nominal, 
      -(mEvaBig_flow_nominal + mEvaSmall_flow_nominal)}, 
    dp_nominal={1000,-1000,-1000}) 
    annotation (Placement(transformation(extent={{30,-110},{50,-90}})));

  Buildings.Fluid.FixedResistances.Junction jun_chi_splt2(
    redeclare package Medium = Medium, 
    energyDynamics=Modelica.Fluid.Types.Dynamics.SteadyState, 
    m_flow_nominal={mEvaBig_flow_nominal + mEvaSmall_flow_nominal, 
      -mEvaBig_flow_nominal,-mEvaSmall_flow_nominal}, 
    dp_nominal={1000,-1000,-1000}) 
    annotation (Placement(transformation(extent={{90,-110},{110,-90}})));

  Buildings.Fluid.FixedResistances.Junction jun_sup1(
    redeclare package Medium = Medium, 
    energyDynamics=Modelica.Fluid.Types.Dynamics.SteadyState, 
    m_flow_nominal={mEvaBig_flow_nominal,mEvaBig_flow_nominal, 
      -2*mEvaBig_flow_nominal}, 
    dp_nominal={1000,1000,-1000}) 
    annotation (Placement(transformation(extent={{-130,-170},{-110,-150}})));

  Buildings.Fluid.FixedResistances.Junction jun_sup2(
    redeclare package Medium = Medium, 
    energyDynamics=Modelica.Fluid.Types.Dynamics.SteadyState, 
    m_flow_nominal={2*mEvaBig_flow_nominal,mEvaSmall_flow_nominal, 
      -mCHW_flow_nominal}, 
    dp_nominal={1000,1000,-1000}) 
    annotation (Placement(transformation(extent={{-50,-170},{-30,-150}})));

  // ---------------------------------------------------------------------------
  // 末端表冷器与大温差冷水系统
  // ---------------------------------------------------------------------------
  Buildings.Fluid.HeatExchangers.PrescribedOutlet cooCoi(
    redeclare package Medium = Medium, 
    m_flow_nominal=181.8, 
    dp_nominal=30000, 
    use_X_wSet=false, 
    energyDynamics=Modelica.Fluid.Types.Dynamics.SteadyState) 
    annotation (Placement(transformation(extent={{60,-150},{100,-110}})));

  Buildings.Fluid.Sensors.TemperatureTwoPort senTSupCHW(
    redeclare package Medium = Medium, 
    m_flow_nominal=181.8, 
    tau=0) 
    "Terminal entering chilled-water temperature" 
    annotation (Placement(transformation(extent={{-10,-200},{10,-180}})));

  Buildings.Fluid.Sensors.MassFlowRate senMCHW(
    redeclare package Medium = Medium) 
    "Terminal chilled-water mass flow rate" 
    annotation (Placement(transformation(extent={{20,-200},{40,-180}})));

  Buildings.Fluid.Actuators.Valves.TwoWayLinear val(
    redeclare package Medium = Medium, 
    m_flow_nominal=91.7, 
    dpValve_nominal=30000) 
    annotation (Placement(transformation(extent={{20,-80},{40,-60}})));

  Modelica.Blocks.Sources.Constant valOpening(k=0.05) 
    annotation (Placement(transformation(extent={{0,-50},{20,-30}})));

  Buildings.Fluid.Storage.ExpansionVessel expansionVessel(
    redeclare package Medium = Medium, 
    V_start=2.0, 
    p_start=200000) 
    annotation (Placement(transformation(extent={{10,20},{30,40}})));

  Buildings.Fluid.Sensors.RelativePressure senDpCHW(
    redeclare package Medium = Medium) 
    annotation (Placement(transformation(extent={{10,-135},{30,-115}})));

  // ---------------------------------------------------------------------------
  // 冷却侧 3 组独立温差 PID 控制器 (参数放宽调谐：Ti=240, k=0.08，柔化动作)
  // ---------------------------------------------------------------------------
  Modelica.Blocks.Math.Feedback subTCon1 
    annotation (Placement(transformation(extent={{170,180},{190,200}})));
  Modelica.Blocks.Math.Feedback subTCon2 
    annotation (Placement(transformation(extent={{170,140},{190,160}})));
  Modelica.Blocks.Math.Feedback subTCon3 
    annotation (Placement(transformation(extent={{170,100},{190,120}})));

  Modelica.Blocks.Sources.Constant setTConDiff(k=5.0) 
    annotation (Placement(transformation(extent={{210,220},{230,240}})));

  Buildings.Controls.Continuous.LimPID pidCon1(
    controllerType=Modelica.Blocks.Types.SimpleController.PI, 
    k=0.08, 
    Ti=240, 
    initType=Modelica.Blocks.Types.Init.InitialOutput, 
    y_start=0.25, 
    yMin=0.25, 
    yMax=1.0, 
    reverseActing=false) 
    annotation (Placement(transformation(extent={{250,180},{270,200}})));

  Buildings.Controls.Continuous.LimPID pidCon2(
    controllerType=Modelica.Blocks.Types.SimpleController.PI, 
    k=0.08, 
    Ti=240, 
    initType=Modelica.Blocks.Types.Init.InitialOutput, 
    y_start=0.25, 
    yMin=0.25, 
    yMax=1.0, 
    reverseActing=false) 
    annotation (Placement(transformation(extent={{250,140},{270,160}})));

  Buildings.Controls.Continuous.LimPID pidCon3(
    controllerType=Modelica.Blocks.Types.SimpleController.PI, 
    k=0.08, 
    Ti=240, 
    initType=Modelica.Blocks.Types.Init.InitialOutput, 
    y_start=0.25, 
    yMin=0.25, 
    yMax=1.0, 
    reverseActing=false) 
    annotation (Placement(transformation(extent={{250,100},{270,120}})));

  Modelica.Blocks.Sources.Constant towerFanSpeed(k=1.0) 
    annotation (Placement(transformation(extent={{-90,220},{-70,240}})));

equation
  // 天气与建筑围护结构传热连接
  connect(weaDat.weaBus.TDryBul, T_out.T) 
    annotation (Line(points={{-370,200},{-340,200}}, color={0,0,127}));
  connect(T_out.port, theZon.extWall) 
    annotation (Line(points={{-320,200},{-300,200},{-300,174},{-280,174}}, color={191,0,0}));
  connect(T_out.port, theZon.window) 
    annotation (Line(points={{-320,200},{-300,200},{-300,182},{-280,182}}, color={191,0,0}));
  connect(T_out.port, theZon.roof) 
    annotation (Line(points={{-320,200},{-300,200},{-300,210},{-255,210},{-255,190}}, color={191,0,0}));
  connect(T_ground.port, theZon.floor) 
    annotation (Line(points={{-320,130},{-255,130},{-255,150}}, color={191,0,0}));
  // Simplified weather-driven irradiation weights; not geometric facade transposition.
  theZon.solRad = {
    0.7 * weaDat.weaBus.HDirNor + 0.3 * weaDat.weaBus.HDifHor,
    0.9 * weaDat.weaBus.HDirNor + 0.3 * weaDat.weaBus.HDifHor,
    0.7 * weaDat.weaBus.HDirNor + 0.3 * weaDat.weaBus.HDifHor,
    0.1 * weaDat.weaBus.HDirNor + 0.5 * weaDat.weaBus.HDifHor
  };

  // 外部人员、照明及设备显热的对流/辐射连接
  // Positive gain sources inject heat; heatSink remains a separate cooling sink.
  heatSource_Conv.Q_flow = u_Q_int_conv;
  connect(heatSource_Conv.port, theZon.intGainsConv)
    annotation (Line(points={{-240,120},{-226,120},{-226,174},{-230,174}}, color={191,0,0}));
  heatSource_Rad.Q_flow = u_Q_int_rad;
  connect(heatSource_Rad.port, theZon.intGainsRad) 
    annotation (Line(origin={-240,204}, points={{-10,26},{16,26},{16,-25.1111},{10,-25.1111}}, color={191,0,0}));

  // ================= 空间主温控回路 (经过平滑滤波) =================
  filterTRoomSet.u = u_TRoomSet;
  pidRoom.u_s = filterTRoomSet.y;
  connect(theZon.TAir, pidRoom.u_m) 
    annotation (Line(points={{-228.958,187.778},{-180,187.778},{-180,198}}, color={0,0,127}));
  connect(heatSink.port, theZon.intGainsConv) 
    annotation (Line(points={{-200,130},{-190,130},{-190,174},{-230,174}}, color={191,0,0}));

  // ================= 【核心改进】严格“先风后水”分程控制映射 (u_split = 0.70) =================
  u_cool = pidRoom.y;

  // 阶段 1 (u_cool <= 0.70)：风机承担前 70% 负荷，转速由医院底线 0.30 升至 1.00；冷水阀维持 0.15 底线开度
  // 阶段 2 (u_cool > 0.70)：风机保持 1.00 满频；冷水阀开始由 0.15 开大至 1.00 攻坚极热负荷
  y_fan = if noEvent(u_cool <= 0.70) then 
            0.30 + (1.0 - 0.30) * (u_cool / 0.70) 
          else 
            1.0;

  y_valve = if noEvent(u_cool <= 0.70) then 
              0.15 
            else 
              0.15 + (1.0 - 0.15) * ((u_cool - 0.70) / 0.30);

  // ================= 冰蓄冷储能热动力学方程 (国标式 28.4-6) =================
  S_ch = if (E_tes >= E_tes_max) then 0 else u_S_ch;
  S_dis = if (E_tes <= 0) then 0 else min(u_S_dis, S_dis_max);

  der(E_tes) = eta_ch * S_ch - S_dis / eta_dis;
  SOC = E_tes / E_tes_max;

  // 末端空气变风量冷却能力计算 (连续动态调节，允许末端负荷出现合理峰值)
  Q_cool_potential = y_fan * Q_cool_max * 
    max(0, (theZon.TAir - senTSupCHW.T)/max(1.0, (filterTRoomSet.y - senTSupCHW.T)));
  m_chw = senMCHW.m_flow;
  m_chw_safe = noEvent(max(m_chw, mCHW_flow_small));
  Q_water_limit = noEvent(max(0, m_chw))*Medium.cp_const* 
    noEvent(max(0, theZon.TAir - senTSupCHW.T));
  Q_cool_set = y_valve * noEvent(min(Q_cool_potential, Q_water_limit));

  // 冷站需冷量受冰蓄冷削峰与蓄冷充能调节 (净负荷联动方程)
  Q_plant_net = max(0, Q_cool_set + S_ch - S_dis);
  Q_tes_spill = max(0, S_dis - Q_cool_set - S_ch);
  T_return = senTSupCHW.T + Q_plant_net/(m_chw_safe*Medium.cp_const);
  cooCoi.TSet = T_return;

  // 严格热量与电量守恒计算
  Q_cool = Q_cool_set;
  heatSink.Q_flow = -Q_cool;
  Q_balance_error = cooCoi.Q_flow - (Q_cool + S_ch - S_dis + Q_tes_spill);
  P_sys = sum(y_Pchi) + sum(y_Pchp) + sum(y_Pctp);
  der(E_electric) = P_sys;

  // 安全断言约束
  assert(u_S_ch >= 0 and u_S_ch <= S_ch_max and u_S_dis >= 0, 
    "TES inputs must be nonnegative and charge must not exceed 500 kW");
  assert(not (u_S_ch > 0 and u_S_dis > 0), 
    "Simultaneous TES charging and discharging is not supported");
  assert(u_TRoomSet >= 291.15 and u_TRoomSet <= 299.15, 
    "Room setpoint must be between 18 and 26 degC");
  for i in 1:3 loop
    assert(u_chp_speed[i] >= 0.2 and u_chp_speed[i] <= 1.0, 
      "CHW pump command outside 0.2 to 1.0");
    assert(u_chi_TSet[i] >= 278.71 and u_chi_TSet[i] <= 280.15, 
      "Chiller setpoint outside 5.56 to 7 degC");
  end for;

  // 冷却塔湿球温度与恒定风机连接
  connect(weaDat.weaBus.TWetBul, york1.TWetBul) 
    annotation (Line(points={{-370,200},{-365,200},{-365,62},{-360,62}}, color={0,0,127}));
  connect(weaDat.weaBus.TWetBul, york2.TWetBul) 
    annotation (Line(points={{-370,200},{-365,200},{-365,-18},{-360,-18}}, color={0,0,127}));
  connect(weaDat.weaBus.TWetBul, york3.TWetBul) 
    annotation (Line(points={{-370,200},{-365,200},{-365,-98},{-360,-98}}, color={0,0,127}));
  connect(towerFanSpeed.y, york1.y) 
    annotation (Line(points={{-70,230},{-60,230},{-60,110},{-375,110},{-375,67},{-360,67}}, color={0,0,127}));
  connect(towerFanSpeed.y, york2.y) 
    annotation (Line(points={{-70,230},{-60,230},{-60,105},{-370,105},{-370,-13},{-360,-13}}, color={0,0,127}));
  connect(towerFanSpeed.y, york3.y) 
    annotation (Line(points={{-70,230},{-60,230},{-60,100},{-365,100},{-365,-93},{-360,-93}}, color={0,0,127}));

  // 冷却水闭环回路 1, 2, 3
  connect(york1.port_b, mov_ctp1.port_a) 
    annotation (Line(points={{-330,47.5},{-315,47.5},{-315,52},{-300,52}}, color={0,127,255}));
  connect(expCon1.port_a, mov_ctp1.port_a) 
    annotation (Line(points={{-300,75},{-300,52}}, color={0,127,255}));
  connect(mov_ctp1.port_b, senTConIn1.port_a) 
    annotation (Line(points={{-280,52},{-260,52}}, color={0,127,255}));
  connect(senTConIn1.port_b, chi1.port_a1) 
    annotation (Line(points={{-240,52},{-220,52},{-220,65}}, color={0,127,255}));
  connect(chi1.port_b1, senTConOut1.port_a) 
    annotation (Line(points={{-180,65},{-170,65},{-170,92},{-190,92}}, color={0,127,255}));
  connect(senTConOut1.port_b, york1.port_a) 
    annotation (Line(points={{-210,92},{-320,92},{-320,62.5},{-330,62.5}}, color={0,127,255}));

  connect(york2.port_b, mov_ctp2.port_a) 
    annotation (Line(points={{-330,-32.5},{-315,-32.5},{-315,-28},{-300,-28}}, color={0,127,255}));
  connect(expCon2.port_a, mov_ctp2.port_a) 
    annotation (Line(points={{-300,-5},{-300,-28}}, color={0,127,255}));
  connect(mov_ctp2.port_b, senTConIn2.port_a) 
    annotation (Line(points={{-280,-28},{-260,-28}}, color={0,127,255}));
  connect(senTConIn2.port_b, chi2.port_a1) 
    annotation (Line(points={{-240,-28},{-220,-28},{-220,-15}}, color={0,127,255}));
  connect(chi2.port_b1, senTConOut2.port_a) 
    annotation (Line(points={{-180,-15},{-170,-15},{-170,12},{-190,12}}, color={0,127,255}));
  connect(senTConOut2.port_b, york2.port_a) 
    annotation (Line(points={{-210,12},{-320,12},{-320,-17.5},{-330,-17.5}}, color={0,127,255}));

  connect(york3.port_b, mov_ctp3.port_a) 
    annotation (Line(points={{-330,-112.5},{-315,-112.5},{-315,-108},{-300,-108}}, color={0,127,255}));
  connect(expCon3.port_a, mov_ctp3.port_a) 
    annotation (Line(points={{-300,-85},{-300,-108}}, color={0,127,255}));
  connect(mov_ctp3.port_b, senTConIn3.port_a) 
    annotation (Line(points={{-280,-108},{-260,-108}}, color={0,127,255}));
  connect(senTConIn3.port_b, chi3.port_a1) 
    annotation (Line(points={{-240,-108},{-220,-108},{-220,-95}}, color={0,127,255}));
  connect(chi3.port_b1, senTConOut3.port_a) 
    annotation (Line(points={{-180,-95},{-170,-95},{-170,-68},{-190,-68}}, color={0,127,255}));
  connect(senTConOut3.port_b, york3.port_a) 
    annotation (Line(points={{-210,-68},{-320,-68},{-320,-97.5},{-330,-97.5}}, color={0,127,255}));

  // 冷冻水先并后串回水分配 (集水器)
  connect(cooCoi.port_b, jun_ret1.port_1) 
    annotation (Line(points={{100,-130},{130,-130},{130,50},{-70,50}}, color={0,127,255}));
  connect(jun_ret1.port_2, mov_chp1.port_a) 
    annotation (Line(points={{-50,50},{-40,50},{-40,70},{-140,70},{-140,24},{-130,24}}, color={0,127,255}));
  connect(jun_ret1.port_3, jun_ret2.port_1) 
    annotation (Line(points={{-60,40},{-60,20},{-80,20},{-80,-10},{-70,-10}}, color={0,127,255}));
  connect(jun_ret2.port_2, mov_chp2.port_a) 
    annotation (Line(points={{-50,-10},{-40,-10},{-40,5},{-140,5},{-140,-26},{-130,-26}}, color={0,127,255}));
  connect(jun_ret2.port_3, mov_chp3.port_a) 
    annotation (Line(points={{-60,-20},{-60,-76},{-130,-76}}, color={0,127,255}));
  connect(expansionVessel.port_a, jun_ret1.port_1) 
    annotation (Line(points={{20,20},{20,50},{-70,50}}, color={0,127,255}));

  // 冷冻泵并联汇入中间联络总管
  connect(mov_chp1.port_b, jun_pum_mrg1.port_1) 
    annotation (Line(points={{-110,24},{-90,24},{-90,-100},{-70,-100}}, color={0,127,255}));
  connect(mov_chp2.port_b, jun_pum_mrg1.port_2) 
    annotation (Line(points={{-110,-26},{-80,-26},{-80,-90},{-50,-90},{-50,-100}}, color={0,127,255}));
  connect(jun_pum_mrg1.port_3, jun_pum_mrg2.port_1) 
    annotation (Line(points={{-60,-110},{-60,-120},{-20,-120},{-20,-100},{-10,-100}}, color={0,127,255}));
  connect(mov_chp3.port_b, jun_pum_mrg2.port_2) 
    annotation (Line(points={{-110,-76},{-90,-76},{-90,-130},{10,-130},{10,-100}}, color={0,127,255}));

  // 中间总管分流进入 3 台冷机蒸发器
  connect(jun_pum_mrg2.port_3, jun_chi_splt1.port_1) 
    annotation (Line(points={{0,-110},{0,-120},{20,-120},{20,-100},{30,-100}}, color={0,127,255}));
  connect(jun_chi_splt1.port_2, chi1.port_a2) 
    annotation (Line(points={{50,-100},{60,-100},{60,20},{-170,20},{-170,45},{-180,45}}, color={0,127,255}));
  connect(jun_chi_splt1.port_3, jun_chi_splt2.port_1) 
    annotation (Line(points={{40,-110},{40,-120},{80,-120},{80,-100},{90,-100}}, color={0,127,255}));
  connect(jun_chi_splt2.port_2, chi2.port_a2) 
    annotation (Line(points={{110,-100},{120,-100},{120,-50},{-170,-50},{-170,-35},{-180,-35}}, color={0,127,255}));
  connect(jun_chi_splt2.port_3, chi3.port_a2) 
    annotation (Line(points={{100,-110},{100,-125},{-170,-125},{-170,-115},{-180,-115}}, color={0,127,255}));

  // 冷机蒸发器出水汇入分水总管
  connect(chi1.port_b2, jun_sup1.port_1) 
    annotation (Line(points={{-180,45},{-160,45},{-160,-160},{-130,-160}}, color={0,127,255}));
  connect(chi2.port_b2, jun_sup1.port_2) 
    annotation (Line(points={{-180,-35},{-150,-35},{-150,-145},{-110,-145},{-110,-160}}, color={0,127,255}));
  connect(jun_sup1.port_3, jun_sup2.port_1) 
    annotation (Line(points={{-120,-170},{-120,-180},{-60,-180},{-60,-160},{-50,-160}}, color={0,127,255}));
  connect(chi3.port_b2, jun_sup2.port_2) 
    annotation (Line(points={{-180,-115},{-90,-115},{-90,-145},{-30,-145},{-30,-160}}, color={0,127,255}));
  connect(jun_sup2.port_3, senTSupCHW.port_a) 
    annotation (Line(points={{-40,-170},{-40,-190},{-10,-190}}, color={0,127,255}));
  connect(senTSupCHW.port_b, senMCHW.port_a) 
    annotation (Line(points={{10,-190},{20,-190}}, color={0,127,255}));
  connect(senMCHW.port_b, cooCoi.port_a) 
    annotation (Line(points={{40,-190},{50,-190},{50,-130},{60,-130}}, color={0,127,255}));

  // 旁通安全阀与总管恒压差测点
  connect(jun_sup2.port_3, val.port_a) 
    annotation (Line(points={{-40,-170},{-40,-70},{20,-70}}, color={0,127,255}));
  connect(val.port_b, jun_ret1.port_1) 
    annotation (Line(points={{40,-70},{140,-70},{140,50},{-70,50}}, color={0,127,255}));
  connect(valOpening.y, val.y) 
    annotation (Line(points={{20,-40},{30,-40},{30,-58}}, color={0,0,127}));

  connect(senDpCHW.port_a, jun_sup2.port_3) 
    annotation (Line(points={{10,-125},{0,-125},{0,-170},{-40,-170}}, color={0,127,255}));
  connect(senDpCHW.port_b, jun_ret1.port_1) 
    annotation (Line(points={{30,-125},{150,-125},{150,50},{-70,50}}, color={0,127,255}));

  // 冷却泵温差 PID 控制连接
  connect(senTConOut1.T, subTCon1.u1) 
    annotation (Line(points={{-200,102},{-200,190},{170,190}}, color={0,0,127}));
  connect(senTConIn1.T, subTCon1.u2) 
    annotation (Line(points={{-250,63},{-250,182},{180,182}}, color={0,0,127}));
  connect(senTConOut2.T, subTCon2.u1) 
    annotation (Line(points={{-200,22},{-200,150},{170,150}}, color={0,0,127}));
  connect(senTConIn2.T, subTCon2.u2) 
    annotation (Line(points={{-250,-18},{-250,140},{180,140}}, color={0,0,127}));
  connect(senTConOut3.T, subTCon3.u1) 
    annotation (Line(points={{-200,-58},{-200,110},{170,110}}, color={0,0,127}));
  connect(senTConIn3.T, subTCon3.u2) 
    annotation (Line(points={{-250,-98},{-250,100},{180,100}}, color={0,0,127}));

  connect(setTConDiff.y, pidCon1.u_s) 
    annotation (Line(points={{230,230},{240,230},{240,195},{250,195}}, color={0,0,127}));
  connect(setTConDiff.y, pidCon2.u_s) 
    annotation (Line(points={{230,230},{240,230},{240,155},{250,155}}, color={0,0,127}));
  connect(setTConDiff.y, pidCon3.u_s) 
    annotation (Line(points={{230,230},{240,230},{240,115},{250,115}}, color={0,0,127}));
  connect(subTCon1.y, pidCon1.u_m) 
    annotation (Line(points={{189,190},{220,190},{220,185},{250,185}}, color={0,0,127}));
  connect(subTCon2.y, pidCon2.u_m) 
    annotation (Line(points={{189,150},{220,150},{220,145},{250,145}}, color={0,0,127}));
  connect(subTCon3.y, pidCon3.u_m) 
    annotation (Line(points={{189,110},{220,110},{220,105},{250,105}}, color={0,0,127}));
  connect(pidCon1.y, mov_ctp1.y) 
    annotation (Line(points={{270,190},{290,190},{290,75},{-290,75},{-290,64}}, color={0,0,127}));
  connect(pidCon2.y, mov_ctp2.y) 
    annotation (Line(points={{270,150},{300,150},{300,15},{-290,15},{-290,-16}}, color={0,0,127}));
  connect(pidCon3.y, mov_ctp3.y) 
    annotation (Line(points={{270,110},{310,110},{310,-65},{-290,-65},{-290,-96}}, color={0,0,127}));

  // 冷冻泵转速接收 Python 指令 (泵体自带 60s 升速限制自动压平阶跃)
  mov_chp1.y = u_chp_speed[1];
  mov_chp2.y = u_chp_speed[2];
  mov_chp3.y = u_chp_speed[3];

  // 冷机启停与供水设定
  chi1.on = u_chi_on[1];
  chi2.on = u_chi_on[2];
  chi3.on = u_chi_on[3];
  chi1.TSet = u_chi_TSet[1];
  chi2.TSet = u_chi_TSet[2];
  chi3.TSet = u_chi_TSet[3];

  annotation (
    __MWORKS(version="2025a",ContinueSimConfig(
      SaveContinueFile="false", 
      SaveBeforeStop="false", 
      NumberBeforeStop=1, 
      FixedContinueInterval="false", 
      ContinueIntervalLength=3600, 
      ContinueTimeVector)), 
    experiment(
      StartTime=16934400, 
      StopTime=17539200, 
      Interval=900, 
      Tolerance=1e-6, 
      Algorithm=Dassl, 
      InlineIntegrator=false, 
      InlineStepSize=false), 
    Diagram(coordinateSystem(preserveAspectRatio=false, extent={{-400,-220},{350,280}})));
end Model3_ThreeChillersPumps_PID;