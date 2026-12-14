'<ADbasic Header, Headerversion 001.001>
' Process_Number                 = 7
' Initial_Processdelay           = 30000000
' Eventsource                    = Timer
' Control_long_Delays_for_Stop   = No
' Priority                       = Low
' Priority_Low_Level             = 2
' Version                        = 1
' ADbasic_Version                = 6.3.1
' Optimize                       = No
' Optimize_Level                 = 0
' Stacksize                      = 1000
' Info_Last_Save                 = Qudi fiber stretcher
'<Header End>
#Include ADwinGoldII.inc

' Reserved exclusively for this process:
' PAR_40..PAR_57, FPAR_40..FPAR_59, DATA_40..DATA_45
' PAR_58..PAR_59 are the AOM blanking flags shared with slots 11 and 12.
' PAR_45 selects the DAC channel; PAR_46 selects the ADC channel.
' PAR_47 is the program signature; PAR_48 is the running heartbeat.
' PAR_49 enables automatic relock; PAR_50 reports relock direction.
Dim DATA_40[10000] As Float  ' DAC voltage sequence
Dim DATA_41[10000] As Float  ' photodiode voltage samples
Dim DATA_42[11] As Float     ' scan/PID controls [1..9], balance/minimum rate [10..11]
Dim DATA_43[13] As Float     ' APD [1..4], PID [5..8], differential [9..13]
Dim DATA_44[10000] As Float  ' APD scan samples in counts/s
Dim DATA_45[10000] As Float  ' normalized differential scan samples

Dim scan_index As Long
Dim scan_length As Long
Dim scan_ramp_step As Float
Dim scan_approach_step As Float
Dim active_scan_step As Float
Dim scan_at_target As Long
Dim scan_settle_counter As Long
Dim scan_first_settle_events As Long
Dim scan_point_settle_events As Long
Dim scan_integration_events As Long
Dim scan_sample_count As Long
Dim scan_sample_sum As Float
Dim scan_apd_count_sum As Float
Dim scan_cnt1_sum As Float
Dim scan_cnt3_sum As Float
Dim scan_diff_ticks As Float
Dim scan_return_voltage As Float
Dim target_voltage As Float
Dim previous_voltage As Float
Dim pid_p As Float
Dim pid_i As Float
Dim pid_d As Float
Dim pid_setpoint As Float
Dim pid_rate As Float
Dim pid_dt As Float
Dim pid_error As Float
Dim pid_previous_error As Float
Dim pid_integral As Float
Dim pid_derivative As Float
Dim pid_derivative_alpha As Float
Dim pid_origin As Float
Dim pid_bias As Float
Dim pid_unclamped_output As Float
Dim pid_updates As Long
Dim pid_step_limited As Long
Dim pid_rail_limited As Long
Dim raw_input As Float
Dim filtered_input As Float
Dim filter_cutoff As Float
Dim filter_alpha As Float
Dim relock_rate As Float
Dim relock_min_travel As Float
Dim relock_direction As Long
Dim relock_start_voltage As Float
Dim relock_previous_input As Float
Dim relock_travel As Float
Dim relock_time_slope As Long
Dim relock_feedback_gain As Float
Dim relock_crossed As Long
Dim phase_transfer_target As Float
Dim phase_dither As Float
Dim phase_desired_slope As Float
Dim dither_minus As Float
Dim dither_plus As Float
Dim dither_phase As Long
Dim pid_max_step As Float
Dim raw_pid_error As Float
Dim pid_error_initialized As Long
Dim phase_model_offset As Float
Dim phase_model_amplitude As Float
Dim phase_target_cos As Float
Dim phase_target_sin As Float
Dim phase_slope_normalization As Float
Dim phase_argument As Float
Dim phase_center As Float
Dim phase_cos_estimate As Float
Dim phase_sin_estimate As Float
Dim apd_counter_bit As Long
Dim apd_counter_value As Long
Dim apd_previous_count As Long
Dim apd_count_delta As Long
Dim apd_latest_rate As Float
Dim apd_filtered_rate As Float
Dim cnt1_previous As Long
Dim cnt3_previous As Long
Dim cnt1_latched As Long
Dim cnt3_latched As Long
Dim cnt1_delta As Long
Dim cnt3_delta As Long
Dim diff_timer As Long
Dim diff_previous_timer As Long
Dim diff_ticks As Long
Dim diff_rate_scale As Float
Dim diff_signal As Float
Dim diff_filtered_display As Float
Dim diff_valid As Long
Dim diff_dither_minus_valid As Long
Dim hold_dark_feedback As Long
Dim detector_mode_previous As Long

Function clamp_output_voltage(input_voltage) As Float
  If (input_voltage < FPAR_54) Then
    clamp_output_voltage = FPAR_54
  Else
    If (input_voltage > FPAR_55) Then
      clamp_output_voltage = FPAR_55
    Else
      clamp_output_voltage = input_voltage
    EndIf
  EndIf
EndFunction

Function output_voltage_to_bits(input_voltage) As Long
  Dim safe_voltage As Float
  If (input_voltage < FPAR_54) Then
    safe_voltage = FPAR_54
  Else
    If (input_voltage > FPAR_55) Then
      safe_voltage = FPAR_55
    Else
      safe_voltage = input_voltage
    EndIf
  EndIf
  ' 3276.7 maps +10 V to 65535 without overflowing the 16-bit DAC code.
  output_voltage_to_bits = safe_voltage * 3276.7 + 32768
EndFunction

Function adc_bits_to_voltage(input_bits) As Float
  ' FPAR_43 is the positive half-range. Default is the bipolar +/-10 V range.
  adc_bits_to_voltage = (input_bits - 32768) * FPAR_43 / 32768
EndFunction

Function feedback_input() As Float
  If (PAR_53 = 2) Then
    feedback_input = diff_signal
  Else
    If (PAR_53 = 1) Then
      feedback_input = apd_latest_rate
    Else
      feedback_input = adc_bits_to_voltage(ADC(PAR_46))
    EndIf
  EndIf
EndFunction

Function normalized_difference(count1, count3) As Float
  Dim weighted3 As Float
  weighted3 = DATA_42[10] * count3
  normalized_difference = (count1 - weighted3) / (count1 + weighted3)
EndFunction

Function pid_control_output(center_voltage, dither_margin) As Float
  Dim integral_increment As Float
  Dim requested As Float
  Dim step_min As Float
  Dim step_max As Float
  Dim rail_min As Float
  Dim rail_max As Float

  ' Keep the integral contribution in volts so changing Ki affects only
  ' future accumulation. D has its own low-pass filter.
  pid_derivative = pid_derivative + pid_derivative_alpha * ((pid_error - pid_previous_error) / pid_dt - pid_derivative)
  pid_previous_error = pid_error
  integral_increment = pid_i * pid_error * pid_dt
  requested = pid_origin + pid_p * pid_error + pid_integral + pid_d * pid_derivative
  pid_unclamped_output = requested + integral_increment
  step_min = center_voltage - pid_max_step
  step_max = center_voltage + pid_max_step
  rail_min = FPAR_54 + dither_margin
  rail_max = FPAR_55 - dither_margin

  ' Allow I to unwind even when P or D still puts the command past a limit.
  If ((((pid_unclamped_output > step_max) OR (pid_unclamped_output > rail_max)) AND (integral_increment > 0.0)) OR (((pid_unclamped_output < step_min) OR (pid_unclamped_output < rail_min)) AND (integral_increment < 0.0))) Then
    pid_unclamped_output = requested
  Else
    pid_integral = pid_integral + integral_increment
  EndIf

  requested = pid_unclamped_output
  pid_updates = pid_updates + 1
  If ((requested < rail_min) OR (requested > rail_max)) Then
    pid_rail_limited = pid_rail_limited + 1
  EndIf
  If (requested > step_max) Then
    requested = step_max
    pid_step_limited = pid_step_limited + 1
  Else
    If (requested < step_min) Then
      requested = step_min
      pid_step_limited = pid_step_limited + 1
    EndIf
  EndIf
  If (requested > rail_max) Then
    requested = rail_max
  Else
    If (requested < rail_min) Then
      requested = rail_min
    EndIf
  EndIf
  DATA_43[5] = pid_updates
  DATA_43[6] = pid_step_limited
  DATA_43[7] = pid_rail_limited
  pid_control_output = requested
EndFunction

Init:
  PAR_40 = 0       ' command: 0 none, 1 scan, 2 stop/zero, 3 PID, 4 PID hold, 5 PID update
  PAR_41 = 0       ' scan length
  PAR_42 = 0       ' acquired samples
  PAR_43 = 0       ' state: 0 idle, 1 scan, 2 complete, 3 PID, 4 relock, 5 relock failed, -1 error
  PAR_44 = 0       ' error code
  If ((PAR_45 < 1) OR (PAR_45 > 8)) Then
    PAR_45 = 7     ' configured DAC channel; safe fallback
  EndIf
  If ((PAR_46 < 1) OR (PAR_46 > 8)) Then
    PAR_46 = 5     ' configured ADC channel; safe fallback
  EndIf
  PAR_47 = 705415  ' current fiber-stretcher program signature
  PAR_48 = 0       ' heartbeat, incremented once per Event
  If ((PAR_49 <> 0) AND (PAR_49 <> 1)) Then
    PAR_49 = 1     ' automatic rail-to-rail relock enabled
  EndIf
  PAR_50 = 0       ' relock/phase-transfer direction
  If (((PAR_51 <> 0) AND (PAR_51 <> 1)) AND (PAR_51 <> 2)) Then
    PAR_51 = 0
  EndIf
  PAR_52 = 0       ' completed equivalent-phase transfers
  If ((PAR_53 < 0) OR (PAR_53 > 2)) Then
    PAR_53 = 0     ' detector: 0 analog photodiode, 1 single APD, 2 differential
  EndIf
  If ((PAR_54 < 1) OR (PAR_54 > 4)) Then
    PAR_54 = 1
  EndIf
  If (PAR_54 = 1) Then
    apd_counter_bit = 1
  Else
    If (PAR_54 = 2) Then
      apd_counter_bit = 2
    Else
      If (PAR_54 = 3) Then
        apd_counter_bit = 4
      Else
        apd_counter_bit = 8
      EndIf
    EndIf
  EndIf
  If ((PAR_55 < 1) OR (PAR_55 > 15)) Then
    PAR_55 = apd_counter_bit
  Else
    If ((PAR_55 And apd_counter_bit) = 0) Then
      PAR_55 = apd_counter_bit
    EndIf
  EndIf
  ' Do not touch the shared counter until this process is explicitly switched
  ' to APD mode. This keeps an analog-PD fiber process independent from a
  ' cavity process that may own a different detector (and vice versa).
  PAR_56 = 0
  PAR_57 = 0
  FPAR_40 = 0.0    ' target/output voltage
  FPAR_41 = 0.5    ' physical scan speed in V/s
  FPAR_42 = 0.0    ' latest photodiode input voltage
  If ((FPAR_43 <= 0.0) OR (FPAR_43 > 10.0)) Then
    FPAR_43 = 10.0
  EndIf
  If ((FPAR_48 < 1.0) OR (FPAR_48 > 10000.0)) Then
    FPAR_48 = 50.0
  EndIf
  If ((FPAR_50 < 0.1) OR (FPAR_50 > FPAR_48 / 2.0)) Then
    FPAR_50 = FPAR_48 / 5.0
  EndIf
  If ((FPAR_52 < 0.01) OR (FPAR_52 > 5.0)) Then
    FPAR_52 = 0.5  ' automatic relock ramp rate in V/s
  EndIf
  If (FPAR_53 < 0.05) Then
    FPAR_53 = 0.5  ' travel before accepting a setpoint crossing
  EndIf
  If (FPAR_54 <> 0.0) Then
    FPAR_54 = 0.0  ' safe lower output limit
    FPAR_55 = 5.0  ' fiber-stretcher default upper output limit
  EndIf
  If ((FPAR_55 < 0.1) OR (FPAR_55 > 10.0)) Then
    FPAR_54 = 0.0
    FPAR_55 = 5.0
  EndIf
  If (FPAR_53 > (FPAR_55 - FPAR_54 - 0.05)) Then
    FPAR_53 = 0.5
  EndIf
  If ((FPAR_56 < 0.0) OR (FPAR_56 > FPAR_55 - FPAR_54)) Then
    FPAR_56 = 0.0
  EndIf
  If ((FPAR_57 < 0.01) OR (FPAR_57 >= (FPAR_55 - FPAR_54) / 2.0)) Then
    FPAR_57 = 0.25
  EndIf
  If ((FPAR_58 < 0.0001) OR (FPAR_58 >= (FPAR_55 - FPAR_54) / 2.0)) Then
    FPAR_58 = 0.01
  EndIf
  FPAR_49 = 0.0    ' current PID/derivative error
  FPAR_51 = 0.0    ' low-pass filtered photodiode voltage
  scan_index = 0
  scan_length = 0
  scan_at_target = 0
  scan_settle_counter = 0
  scan_first_settle_events = 0
  scan_point_settle_events = 0
  scan_integration_events = 1
  scan_sample_count = 0
  scan_sample_sum = 0.0
  scan_apd_count_sum = 0.0
  previous_voltage = 0.0
  pid_p = FPAR_44
  pid_i = FPAR_45
  pid_d = FPAR_46
  pid_setpoint = FPAR_47
  pid_rate = FPAR_48
  pid_dt = 1.0 / pid_rate
  filter_cutoff = FPAR_50
  filter_alpha = 6.2831853 * filter_cutoff / (pid_rate + 6.2831853 * filter_cutoff)
  relock_rate = FPAR_52
  relock_min_travel = FPAR_53
  relock_direction = 0
  relock_start_voltage = 0.0
  relock_previous_input = 0.0
  pid_error = 0.0
  pid_previous_error = 0.0
  pid_integral = 0.0
  pid_derivative = 0.0
  pid_origin = 0.0
  pid_bias = 0.0
  raw_input = 0.0
  filtered_input = 0.0
  phase_transfer_target = 0.0
  phase_dither = FPAR_58
  phase_desired_slope = FPAR_59
  dither_phase = 0
  If ((DATA_42[1] < 0.0) OR (DATA_42[1] > 10.0)) Then
    DATA_42[1] = 2.0
  EndIf
  If ((DATA_42[2] < 0.0) OR (DATA_42[2] > 1.0)) Then
    DATA_42[2] = 0.002
  EndIf
  If ((DATA_42[3] < 0.0001) OR (DATA_42[3] > FPAR_55 - FPAR_54)) Then
    DATA_42[3] = 0.01
  EndIf
  pid_max_step = DATA_42[3]
  If ((DATA_42[4] < 0.0001) OR (DATA_42[4] > 1.0)) Then
    DATA_42[4] = 0.01
  EndIf
  pid_error_initialized = 0
  phase_model_offset = 0.0
  phase_model_amplitude = 1.0
  phase_target_cos = 1.0
  phase_target_sin = 0.0
  detector_mode_previous = -1
  apd_counter_value = 0
  apd_previous_count = 0
  apd_count_delta = 0
  apd_latest_rate = 0.0
  apd_filtered_rate = 0.0
  DATA_43[1] = 0.0
  DATA_43[2] = 0.0
  DATA_43[3] = 0.0
  DATA_43[4] = apd_counter_value
  DATA_42[9] = 0.30
  DATA_43[5] = 0
  DATA_43[6] = 0
  DATA_43[7] = 0
  DATA_43[8] = DATA_42[9]
  DATA_42[10] = 1.0
  DATA_42[11] = 1000.0
  DATA_43[9] = 0.0
  DATA_43[10] = 0.0
  DATA_43[11] = 0.0
  DATA_43[12] = 0.0
  DATA_43[13] = 0.0
  ' The T11 does not reliably apply Initial_Processdelay from the compiled
  ' header to this low-priority process. Set it explicitly before Event runs.
  Processdelay = 30000000
  DAC(PAR_45, output_voltage_to_bits(0.0))

Event:
  If (PAR_48 >= 2000000000) Then
    PAR_48 = 0
  Else
    PAR_48 = PAR_48 + 1
  EndIf
  diff_valid = 0
  cnt1_delta = 0
  cnt3_delta = 0
  diff_ticks = 0
  If (PAR_53 = 2) Then
    If (detector_mode_previous <> 2) Then
      ' Use the configured shared mask and preserve existing counter totals.
      Cnt_SE_Diff(0)
      Cnt_Mode(1, 0)
      Cnt_Mode(3, 0)
      Cnt_Enable(PAR_55)
      diff_signal = 0.0
      diff_filtered_display = 0.0
      DATA_43[9] = 0.0
      DATA_43[10] = 0.0
    EndIf
    diff_timer = Read_Timer()
    Cnt_Latch(0101b)
    cnt1_latched = Cnt_Read_Latch(1)
    cnt3_latched = Cnt_Read_Latch(3)
    If (detector_mode_previous = 2) Then
      diff_ticks = diff_timer - diff_previous_timer
      cnt1_delta = Abs(cnt1_latched - cnt1_previous)
      cnt3_delta = Abs(cnt3_latched - cnt3_previous)
      If (diff_ticks > 0) Then
        diff_rate_scale = 300000000.0 / diff_ticks
        DATA_43[9] = cnt1_delta * diff_rate_scale
        DATA_43[10] = cnt3_delta * diff_rate_scale
        If (((DATA_43[9] + DATA_43[10]) >= DATA_42[11]) AND ((PAR_58 = 0) AND (PAR_59 = 0))) Then
          diff_signal = normalized_difference(cnt1_delta, cnt3_delta)
          diff_valid = 1
          If (DATA_43[13] = 0) Then
            diff_filtered_display = diff_signal
          Else
            diff_filtered_display = diff_filtered_display + 0.2 * (diff_signal - diff_filtered_display)
          EndIf
        EndIf
      EndIf
    EndIf
    cnt1_previous = cnt1_latched
    cnt3_previous = cnt3_latched
    diff_previous_timer = diff_timer
    DATA_43[11] = diff_signal
    DATA_43[12] = diff_filtered_display
    DATA_43[13] = diff_valid
  EndIf
  If (PAR_53 = 1) Then
    If (detector_mode_previous <> 1) Then
      ' Acquire and initialize only the selected counter. Qudi prevents a
      ' second active lock from claiming this same physical counter.
      Cnt_Enable(PAR_55 - apd_counter_bit)
      Cnt_SE_Diff(0)
      Cnt_Mode(PAR_54, 0)
      Cnt_Clear(apd_counter_bit)
      Cnt_Enable(PAR_55)
      apd_counter_value = Cnt_Read(PAR_54)
      apd_previous_count = apd_counter_value
      apd_count_delta = 0
      apd_latest_rate = 0.0
      apd_filtered_rate = 0.0
    Else
      apd_counter_value = Cnt_Read(PAR_54)
      apd_count_delta = apd_counter_value - apd_previous_count
      apd_previous_count = apd_counter_value
      apd_latest_rate = Abs(apd_count_delta) * 300000000.0 / Processdelay
      apd_filtered_rate = apd_filtered_rate + 0.2 * (apd_latest_rate - apd_filtered_rate)
    EndIf
    PAR_56 = Cnt_Get_Status(PAR_54)
    DATA_43[1] = apd_latest_rate
    DATA_43[2] = apd_filtered_rate
    DATA_43[3] = Abs(apd_count_delta)
    DATA_43[4] = apd_counter_value
  Else
    apd_count_delta = 0
    PAR_56 = 0
    DATA_43[1] = 0.0
    DATA_43[2] = 0.0
    DATA_43[3] = 0.0
    DATA_43[4] = 0.0
  EndIf
  detector_mode_previous = PAR_53

  hold_dark_feedback = 0
  If ((PAR_53 = 2) AND (diff_valid = 0)) Then
    If ((PAR_40 = 0) AND (PAR_43 >= 3)) Then
      If (PAR_43 <> 6) Then
        hold_dark_feedback = 1
      EndIf
    EndIf
  EndIf
  ' Hold the controller while the locking laser is blanked. PAR_59 keeps one
  ' additional detector interval out of the loop after the AOM turns on.
  If (((PAR_58 = 1) OR (PAR_59 = 1)) OR (hold_dark_feedback = 1)) Then
    raw_input = feedback_input()
    FPAR_42 = raw_input
    FPAR_51 = raw_input
    FPAR_49 = 0.0
    pid_error_initialized = 0
    diff_dither_minus_valid = 0
    If ((PAR_58 = 0) AND (PAR_59 = 1)) Then
      PAR_59 = 0
    EndIf
  Else

  If (PAR_40 = 2) Then
    DAC(PAR_45, output_voltage_to_bits(0.0))
    FPAR_40 = 0.0
    previous_voltage = 0.0
    pid_integral = 0.0
    pid_error = 0.0
    FPAR_49 = 0.0
    scan_index = 0
    PAR_42 = 0
    PAR_43 = 0
    PAR_50 = 0
    relock_direction = 0
    PAR_40 = 0
    Processdelay = 30000000

  Else
    If (PAR_40 = 1) Then
      If ((((PAR_43 = 3) OR (PAR_43 = 4)) OR (PAR_43 = 6)) OR (PAR_43 = 7)) Then
        PAR_44 = 3
        PAR_40 = 0
      Else
        If ((PAR_41 < 2) OR (PAR_41 > 10000)) Then
          PAR_44 = 1
          PAR_43 = -1
          PAR_40 = 0
          DAC(PAR_45, output_voltage_to_bits(0.0))
          FPAR_40 = 0.0
        Else
          If ((FPAR_41 < 0.001) OR (FPAR_41 > 2.0)) Then
            PAR_44 = 2
            PAR_43 = -1
            PAR_40 = 0
            DAC(PAR_45, output_voltage_to_bits(0.0))
            FPAR_40 = 0.0
          Else
            scan_length = PAR_41
            scan_index = 1
            scan_return_voltage = clamp_output_voltage(FPAR_40)
            scan_ramp_step = FPAR_41 / 10000.0
            ' Approach the first point smoothly but independently of a very slow scan.
            scan_approach_step = 2.0 / 10000.0
            scan_at_target = 0
            scan_settle_counter = 0
            scan_first_settle_events = DATA_42[1] * 10000.0
            scan_point_settle_events = DATA_42[2] * 10000.0
            scan_integration_events = DATA_42[4] * 10000.0
            If (scan_integration_events < 1) Then
              scan_integration_events = 1
            EndIf
            scan_sample_count = 0
            scan_sample_sum = 0.0
            scan_apd_count_sum = 0.0
            scan_cnt1_sum = 0.0
            scan_cnt3_sum = 0.0
            scan_diff_ticks = 0.0
            PAR_42 = 0
            PAR_43 = 1
            PAR_44 = 0
            PAR_40 = 0
            Processdelay = 30000
            previous_voltage = clamp_output_voltage(FPAR_40)
          EndIf
        EndIf
      EndIf
    Else
      If (PAR_40 = 3) Then
        If (((PAR_43 = 1) OR (PAR_43 = 6)) OR (PAR_43 = 7)) Then
          PAR_44 = 3
          PAR_40 = 0
        Else
          If ((FPAR_48 < 1.0) OR (FPAR_48 > 10000.0)) Then
            PAR_44 = 4
            PAR_43 = -1
            PAR_40 = 0
          Else
            If ((FPAR_50 < 0.1) OR (FPAR_50 > FPAR_48 / 2.0)) Then
              PAR_44 = 5
              PAR_43 = -1
              PAR_40 = 0
            Else
              pid_p = FPAR_44
              pid_i = FPAR_45
              pid_d = FPAR_46
              pid_setpoint = FPAR_47
              pid_rate = FPAR_48
              pid_dt = 1.0 / pid_rate
              filter_cutoff = FPAR_50
              filter_alpha = 6.2831853 * filter_cutoff / (pid_rate + 6.2831853 * filter_cutoff)
              relock_rate = FPAR_52
              relock_min_travel = FPAR_53
              raw_input = feedback_input()
              filtered_input = raw_input
              FPAR_42 = raw_input
              FPAR_51 = filtered_input
              pid_error = pid_setpoint - filtered_input
              pid_previous_error = pid_error
              pid_integral = 0.0
              pid_bias = clamp_output_voltage(FPAR_40)
              pid_origin = pid_bias
              previous_voltage = pid_bias
              pid_derivative = 0.0
              pid_updates = 0
              pid_step_limited = 0
              pid_rail_limited = 0
              DATA_43[5] = 0
              DATA_43[6] = 0
              DATA_43[7] = 0
              DATA_43[8] = DATA_42[9]
              pid_derivative_alpha = 6.2831853 * DATA_43[8] / (pid_rate + 6.2831853 * DATA_43[8])
              FPAR_49 = pid_error
              PAR_43 = 3
              PAR_50 = 0
              relock_direction = 0
              phase_dither = FPAR_58
              phase_desired_slope = FPAR_59
              dither_phase = 0
              pid_error_initialized = 0
              phase_model_offset = DATA_42[5]
              phase_model_amplitude = DATA_42[6]
              phase_target_cos = DATA_42[7]
              phase_target_sin = DATA_42[8]
              phase_slope_normalization = phase_model_amplitude * phase_target_sin
              If (PAR_51 = 2) Then
                ' Direct phase mode is selected only on a sufficiently steep
                ' fringe. Convert detector error to the same dimensionless
                ' phase error used by the dither estimator.
                If (Abs(phase_slope_normalization) > 0.000001) Then
                  pid_error = (filtered_input - pid_setpoint) / phase_slope_normalization
                  If (pid_error > 1.0) Then
                    pid_error = 1.0
                  Else
                    If (pid_error < -1.0) Then
                      pid_error = -1.0
                    EndIf
                  EndIf
                Else
                  pid_error = 0.0
                EndIf
                pid_previous_error = pid_error
                FPAR_49 = pid_error
              EndIf
              pid_max_step = DATA_42[3]
              PAR_44 = 0
              PAR_40 = 0
              If (PAR_51 = 1) Then
                target_voltage = clamp_output_voltage(pid_bias - phase_dither)
                DAC(PAR_45, output_voltage_to_bits(target_voltage))
                FPAR_40 = target_voltage
                Processdelay = 300000000 / (pid_rate * 2.0)
              Else
                Processdelay = 300000000 / pid_rate
              EndIf
            EndIf
          EndIf
        EndIf
      Else
        If (PAR_40 = 4) Then
          If (((PAR_43 = 3) OR (PAR_43 = 4)) OR (PAR_43 = 7)) Then
            If (PAR_51 = 1) Then
              DAC(PAR_45, output_voltage_to_bits(pid_bias))
              FPAR_40 = pid_bias
              previous_voltage = pid_bias
            EndIf
            PAR_43 = 0
            PAR_50 = 0
            relock_direction = 0
            pid_integral = 0.0
            pid_error = 0.0
            FPAR_49 = 0.0
            Processdelay = 30000000
          EndIf
          PAR_40 = 0
        Else
          If (PAR_40 = 5) Then
            If (((PAR_43 = 3) OR (PAR_43 = 4)) OR (PAR_43 = 7)) Then
              If ((FPAR_48 >= 1.0) AND (FPAR_48 <= 10000.0)) Then
                If ((FPAR_50 >= 0.1) AND (FPAR_50 <= FPAR_48 / 2.0)) Then
                  ' Rebase P/D gain edits at the currently applied center.
                  If ((PAR_43 = 3) AND ((pid_p <> FPAR_44) OR (pid_d <> FPAR_46))) Then
                    pid_origin = pid_bias - FPAR_44 * pid_error - pid_integral - FPAR_46 * pid_derivative
                  EndIf
                  If (pid_setpoint <> FPAR_47) Then
                    pid_error_initialized = 0
                  EndIf
                  pid_p = FPAR_44
                  pid_i = FPAR_45
                  pid_d = FPAR_46
                  pid_setpoint = FPAR_47
                  pid_rate = FPAR_48
                  pid_dt = 1.0 / pid_rate
                  filter_cutoff = FPAR_50
                  filter_alpha = 6.2831853 * filter_cutoff / (pid_rate + 6.2831853 * filter_cutoff)
                  relock_rate = FPAR_52
                  relock_min_travel = FPAR_53
                  phase_dither = FPAR_58
                  phase_desired_slope = FPAR_59
                  phase_model_offset = DATA_42[5]
                  phase_model_amplitude = DATA_42[6]
                  phase_target_cos = DATA_42[7]
                  phase_target_sin = DATA_42[8]
                  phase_slope_normalization = phase_model_amplitude * phase_target_sin
                  pid_max_step = DATA_42[3]
                  DATA_43[8] = DATA_42[9]
                  pid_derivative_alpha = 6.2831853 * DATA_43[8] / (pid_rate + 6.2831853 * DATA_43[8])
                  pid_updates = 0
                  pid_step_limited = 0
                  pid_rail_limited = 0
                  DATA_43[5] = 0
                  DATA_43[6] = 0
                  DATA_43[7] = 0
                  If (PAR_51 = 1) Then
                    Processdelay = 300000000 / (pid_rate * 2.0)
                  Else
                    Processdelay = 300000000 / pid_rate
                  EndIf
                  PAR_44 = 0
                Else
                  PAR_44 = 5
                EndIf
              Else
                PAR_44 = 4
              EndIf
            EndIf
            PAR_40 = 0
          Else
            If (PAR_43 = 1) Then
              If (scan_at_target = 1) Then
                If (((scan_index = 1) AND (scan_settle_counter < scan_first_settle_events)) OR ((scan_index > 1) AND (scan_settle_counter < scan_point_settle_events))) Then
                  ' Keep converting during the settling interval, but discard
                  ' these values. The first stored point therefore contains
                  ' only samples acquired after the actuator has settled.
                  FPAR_42 = adc_bits_to_voltage(ADC(PAR_46))
                  scan_sample_count = 0
                  scan_sample_sum = 0.0
                  scan_apd_count_sum = 0.0
                  scan_cnt1_sum = 0.0
                  scan_cnt3_sum = 0.0
                  scan_diff_ticks = 0.0
                  scan_settle_counter = scan_settle_counter + 1
                Else
                  If (scan_sample_count < scan_integration_events) Then
                    FPAR_42 = adc_bits_to_voltage(ADC(PAR_46))
                    scan_sample_sum = scan_sample_sum + FPAR_42
                    scan_apd_count_sum = scan_apd_count_sum + Abs(apd_count_delta)
                    If (PAR_53 = 2) Then
                      scan_cnt1_sum = scan_cnt1_sum + cnt1_delta
                      scan_cnt3_sum = scan_cnt3_sum + cnt3_delta
                      scan_diff_ticks = scan_diff_ticks + diff_ticks
                    EndIf
                    scan_sample_count = scan_sample_count + 1
                  Else
                    FPAR_42 = scan_sample_sum / scan_sample_count
                    FPAR_51 = FPAR_42
                    DATA_41[scan_index] = FPAR_42
                    DATA_44[scan_index] = scan_apd_count_sum * 300000000.0 / (scan_sample_count * Processdelay)
                    If (PAR_53 = 2) Then
                      ' 2.0 is outside the physical range and marks an invalid point.
                      DATA_45[scan_index] = 2.0
                      If ((scan_diff_ticks > 0) AND ((scan_cnt1_sum + scan_cnt3_sum) > 0)) Then
                        If (((scan_cnt1_sum + scan_cnt3_sum) * 300000000.0) >= (DATA_42[11] * scan_diff_ticks)) Then
                          DATA_45[scan_index] = normalized_difference(scan_cnt1_sum, scan_cnt3_sum)
                        EndIf
                      EndIf
                    EndIf
                    PAR_42 = scan_index
                    scan_index = scan_index + 1
                    scan_settle_counter = 0
                    scan_sample_count = 0
                    scan_sample_sum = 0.0
                    scan_apd_count_sum = 0.0
                    scan_cnt1_sum = 0.0
                    scan_cnt3_sum = 0.0
                    scan_diff_ticks = 0.0
                    If (scan_index > scan_length) Then
                      ' Keep the scan active until the DAC has returned smoothly
                      ' to the target selected before the scan.
                      PAR_43 = 6
                    Else
                      scan_at_target = 0
                      target_voltage = clamp_output_voltage(DATA_40[scan_index])
                      If (previous_voltage < target_voltage - scan_ramp_step) Then
                        previous_voltage = previous_voltage + scan_ramp_step
                      Else
                        If (previous_voltage > target_voltage + scan_ramp_step) Then
                          previous_voltage = previous_voltage - scan_ramp_step
                        Else
                          previous_voltage = target_voltage
                          scan_at_target = 1
                        EndIf
                      EndIf
                      DAC(PAR_45, output_voltage_to_bits(previous_voltage))
                      FPAR_40 = previous_voltage
                    EndIf
                  EndIf
                EndIf
              Else
                target_voltage = clamp_output_voltage(DATA_40[scan_index])
                If (scan_index = 1) Then
                  active_scan_step = scan_approach_step
                Else
                  active_scan_step = scan_ramp_step
                EndIf
                If (previous_voltage < target_voltage - active_scan_step) Then
                  previous_voltage = previous_voltage + active_scan_step
                Else
                  If (previous_voltage > target_voltage + active_scan_step) Then
                    previous_voltage = previous_voltage - active_scan_step
                  Else
                    previous_voltage = target_voltage
                    scan_at_target = 1
                  EndIf
                EndIf
                DAC(PAR_45, output_voltage_to_bits(previous_voltage))
                FPAR_40 = previous_voltage
              EndIf
            Else
              If (PAR_43 = 3) Then
                If (PAR_51 = 1) Then
                  raw_input = feedback_input()
                  FPAR_42 = raw_input
                  If (dither_phase = 0) Then
                    dither_minus = raw_input
                    diff_dither_minus_valid = 1
                    target_voltage = clamp_output_voltage(pid_bias + phase_dither)
                    DAC(PAR_45, output_voltage_to_bits(target_voltage))
                    FPAR_40 = target_voltage
                    dither_phase = 1
                  Else
                    If ((PAR_53 = 2) AND (diff_dither_minus_valid = 0)) Then
                      ' Resume at the minus position to acquire a fresh dither pair.
                      target_voltage = clamp_output_voltage(pid_bias - phase_dither)
                      DAC(PAR_45, output_voltage_to_bits(target_voltage))
                      FPAR_40 = target_voltage
                      dither_phase = 0
                    Else
                      dither_plus = raw_input
                      filtered_input = filtered_input + filter_alpha * (((dither_minus + dither_plus) / 2.0) - filtered_input)
                      FPAR_51 = filtered_input
                      phase_argument = 6.2831853 * phase_dither / FPAR_56
                      phase_center = (dither_minus + dither_plus) / 2.0
                      phase_cos_estimate = (phase_center - phase_model_offset) / (phase_model_amplitude * Cos(phase_argument))
                      phase_sin_estimate = -(dither_plus - dither_minus) / (2.0 * phase_model_amplitude * Sin(phase_argument))
                      raw_pid_error = phase_target_sin * phase_cos_estimate - phase_target_cos * phase_sin_estimate
                      If (raw_pid_error > 1.0) Then
                        raw_pid_error = 1.0
                      Else
                        If (raw_pid_error < -1.0) Then
                          raw_pid_error = -1.0
                        EndIf
                      EndIf
                      If (pid_error_initialized = 0) Then
                        pid_error = raw_pid_error
                        pid_previous_error = raw_pid_error
                        pid_derivative = 0.0
                        pid_error_initialized = 1
                      Else
                        pid_error = pid_error + filter_alpha * (raw_pid_error - pid_error)
                      EndIf
                      FPAR_49 = pid_error
                      pid_bias = pid_control_output(pid_bias, phase_dither)
                      target_voltage = clamp_output_voltage(pid_bias - phase_dither)
                      DAC(PAR_45, output_voltage_to_bits(target_voltage))
                      FPAR_40 = target_voltage
                      previous_voltage = target_voltage
                      dither_phase = 0
                      If (PAR_49 = 1) Then
                        If (FPAR_56 > 0.0) Then
                          If ((pid_bias <= FPAR_54 + FPAR_57) OR (pid_bias >= FPAR_55 - FPAR_57)) Then
                            If (pid_bias <= FPAR_54 + FPAR_57) Then
                              relock_direction = 1
                            Else
                              relock_direction = -1
                            EndIf
                            phase_transfer_target = pid_bias + relock_direction * FPAR_56
                            If ((phase_transfer_target >= FPAR_54 + FPAR_57) AND (phase_transfer_target <= FPAR_55 - FPAR_57)) Then
                              PAR_50 = relock_direction
                              PAR_43 = 7
                              Processdelay = 300000000 / pid_rate
                            EndIf
                          EndIf
                        EndIf
                      EndIf
                    EndIf
                  EndIf
                Else
                  raw_input = feedback_input()
                filtered_input = filtered_input + filter_alpha * (raw_input - filtered_input)
                FPAR_42 = raw_input
                FPAR_51 = filtered_input
                If (PAR_51 = 2) Then
                  raw_pid_error = (filtered_input - pid_setpoint) / phase_slope_normalization
                  If (raw_pid_error > 1.0) Then
                    raw_pid_error = 1.0
                  Else
                    If (raw_pid_error < -1.0) Then
                      raw_pid_error = -1.0
                    EndIf
                  EndIf
                  pid_error = raw_pid_error
                Else
                  pid_error = pid_setpoint - filtered_input
                EndIf
                FPAR_49 = pid_error
                If (pid_error_initialized = 0) Then
                  pid_previous_error = pid_error
                  pid_derivative = 0.0
                  pid_error_initialized = 1
                EndIf
                target_voltage = pid_control_output(previous_voltage, 0.0)

                ' Start a smooth search toward the opposite rail only after the
                ' controller is already at a rail and still asks to move beyond it.
                If ((PAR_49 = 1) AND (((pid_unclamped_output < FPAR_54) AND (FPAR_40 <= FPAR_54 + 0.05)) OR ((pid_unclamped_output > FPAR_55) AND (FPAR_40 >= FPAR_55 - 0.05)))) Then
                  If (pid_unclamped_output < FPAR_54) Then
                    relock_direction = 1
                  Else
                    relock_direction = -1
                  EndIf
                  relock_start_voltage = clamp_output_voltage(FPAR_40)
                  target_voltage = relock_start_voltage
                  relock_previous_input = filtered_input
                  pid_integral = 0.0
                  PAR_50 = relock_direction
                  PAR_43 = 4
                  PAR_44 = 0
                Else
                  DAC(PAR_45, output_voltage_to_bits(target_voltage))
                  FPAR_40 = target_voltage
                  previous_voltage = target_voltage
                  pid_bias = target_voltage
                EndIf
                  If (PAR_49 = 1) Then
                    If (FPAR_56 > 0.0) Then
                      If ((FPAR_40 <= FPAR_54 + FPAR_57) OR (FPAR_40 >= FPAR_55 - FPAR_57)) Then
                    pid_bias = FPAR_40
                    If (pid_bias <= FPAR_54 + FPAR_57) Then
                      relock_direction = 1
                    Else
                      relock_direction = -1
                    EndIf
                    phase_transfer_target = pid_bias + relock_direction * FPAR_56
                    If ((phase_transfer_target >= FPAR_54 + FPAR_57) AND (phase_transfer_target <= FPAR_55 - FPAR_57)) Then
                      PAR_50 = relock_direction
                      PAR_43 = 7
                    EndIf
                      EndIf
                    EndIf
                  EndIf
                EndIf
              Else
                If (PAR_43 = 7) Then
                  raw_input = feedback_input()
                  FPAR_42 = raw_input
                  FPAR_51 = raw_input
                  target_voltage = clamp_output_voltage(FPAR_40)
                  If (target_voltage < phase_transfer_target - relock_rate * pid_dt) Then
                    target_voltage = target_voltage + relock_rate * pid_dt
                  Else
                    If (target_voltage > phase_transfer_target + relock_rate * pid_dt) Then
                      target_voltage = target_voltage - relock_rate * pid_dt
                    Else
                      target_voltage = phase_transfer_target
                      pid_bias = target_voltage
                      pid_origin = pid_bias
                      If (PAR_51 = 1) Then
                        target_voltage = clamp_output_voltage(pid_bias - phase_dither)
                      EndIf
                      pid_integral = 0.0
                      pid_previous_error = 0.0
                      pid_error_initialized = 0
                      dither_phase = 0
                      PAR_52 = PAR_52 + 1
                      PAR_50 = 0
                      PAR_43 = 3
                      If (PAR_51 = 1) Then
                        Processdelay = 300000000 / (pid_rate * 2.0)
                      EndIf
                    EndIf
                  EndIf
                  DAC(PAR_45, output_voltage_to_bits(target_voltage))
                  FPAR_40 = target_voltage
                  previous_voltage = target_voltage
                Else
                  If (PAR_43 = 4) Then
                  raw_input = feedback_input()
                  filtered_input = filtered_input + filter_alpha * (raw_input - filtered_input)
                  FPAR_42 = raw_input
                  FPAR_51 = filtered_input
                  pid_error = pid_setpoint - filtered_input
                  FPAR_49 = pid_error
                  target_voltage = clamp_output_voltage(FPAR_40)

                  If (relock_direction > 0) Then
                    relock_travel = target_voltage - relock_start_voltage
                  Else
                    relock_travel = relock_start_voltage - target_voltage
                  EndIf

                  ' Select the crossing that gives negative feedback. Direct
                  ' phase mode reverses the level-mode error and normalizes it
                  ' by the signed fitted slope.
                  relock_feedback_gain = pid_p
                  If (relock_feedback_gain = 0.0) Then
                    relock_feedback_gain = pid_i
                  EndIf
                  If (PAR_51 = 2) Then
                    relock_feedback_gain = -relock_feedback_gain * phase_slope_normalization
                  EndIf
                  relock_time_slope = relock_direction
                  If (relock_feedback_gain < 0.0) Then
                    relock_time_slope = -relock_time_slope
                  EndIf
                  relock_crossed = 0
                  If (relock_travel >= relock_min_travel) Then
                    If (relock_time_slope > 0) Then
                      If ((relock_previous_input < pid_setpoint) AND (filtered_input >= pid_setpoint)) Then
                        relock_crossed = 1
                      EndIf
                    Else
                      If ((relock_previous_input > pid_setpoint) AND (filtered_input <= pid_setpoint)) Then
                        relock_crossed = 1
                      EndIf
                    EndIf
                  EndIf

                  If (relock_crossed = 1) Then
                    pid_bias = target_voltage
                    pid_origin = pid_bias
                    pid_integral = 0.0
                    pid_previous_error = pid_error
                    pid_error_initialized = 0
                    PAR_43 = 3
                    PAR_44 = 0
                    PAR_50 = 0
                    relock_direction = 0
                  Else
                    If (((relock_direction > 0) AND (target_voltage >= FPAR_55)) OR ((relock_direction < 0) AND (target_voltage <= FPAR_54))) Then
                      PAR_43 = 5
                      PAR_44 = 6
                      PAR_50 = 0
                      relock_direction = 0
                      Processdelay = 30000000
                    Else
                      target_voltage = clamp_output_voltage(target_voltage + relock_direction * relock_rate * pid_dt)
                      DAC(PAR_45, output_voltage_to_bits(target_voltage))
                      FPAR_40 = target_voltage
                      previous_voltage = target_voltage
                    EndIf
                  EndIf
                  relock_previous_input = filtered_input
                Else
                  If (PAR_43 = 6) Then
                    target_voltage = scan_return_voltage
                    If (previous_voltage < target_voltage - scan_approach_step) Then
                      previous_voltage = previous_voltage + scan_approach_step
                    Else
                      If (previous_voltage > target_voltage + scan_approach_step) Then
                        previous_voltage = previous_voltage - scan_approach_step
                      Else
                        previous_voltage = target_voltage
                        PAR_43 = 2
                        Processdelay = 30000000
                      EndIf
                    EndIf
                    DAC(PAR_45, output_voltage_to_bits(previous_voltage))
                    FPAR_40 = previous_voltage
                    FPAR_42 = feedback_input()
                    FPAR_51 = FPAR_42
                  Else
                    target_voltage = clamp_output_voltage(FPAR_40)
                    If (target_voltage <> previous_voltage) Then
                      DAC(PAR_45, output_voltage_to_bits(target_voltage))
                      previous_voltage = target_voltage
                    EndIf
                    FPAR_40 = target_voltage
                    FPAR_42 = feedback_input()
                    FPAR_51 = FPAR_42
                  EndIf
                EndIf
              EndIf
            EndIf
          EndIf
        EndIf
      EndIf
    EndIf
  EndIf

  EndIf

  EndIf

  If ((PAR_53 = 2) AND (PAR_43 = 3)) Then
    DATA_43[12] = filtered_input
  EndIf

Finish:
  ' Keep the shared counter mask unchanged. Detector ownership is coordinated
  ' by Qudi, and another independent process may still need a counter.
  DAC(PAR_45, output_voltage_to_bits(0.0))
  FPAR_40 = 0.0
  FPAR_49 = 0.0
  FPAR_51 = 0.0
  PAR_43 = 0
