'<ADbasic Header, Headerversion 001.001>
' Process_Number                 = 8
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
' Info_Last_Save                 = Qudi Fabry-Perot peak lock
'<Header End>
#Include ADwinGoldII.inc

' Reserved exclusively for this process:
' PAR_60..PAR_76, FPAR_39 and FPAR_60..FPAR_80, DATA_60..DATA_64
' PAR_65 selects DAC, PAR_66 selects ADC, PAR_67 is the signature.
' PAR_68 is the heartbeat, PAR_70 is dither/capture direction,
' and PAR_71 is photodiode peak polarity (+1 maximum, -1 minimum raw voltage).
Dim DATA_60[10000] As Float
Dim DATA_61[10000] As Float
Dim DATA_62[10] As Float      ' scan/PID controls; [9:10] peak averaging
Dim DATA_63[8] As Float       ' APD live status
Dim DATA_64[10000] As Float   ' selected APD scan samples in counts/s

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
Dim pid_candidate_integral As Float
Dim pid_previous_integral As Float
Dim pid_derivative As Float
Dim pid_origin As Float
Dim pid_bias As Float
Dim pid_unclamped_output As Float
Dim raw_input As Float
Dim filtered_input As Float
Dim filter_cutoff As Float
Dim filter_alpha As Float
Dim capture_voltage As Float
Dim capture_step As Float
Dim dither_amplitude As Float
Dim peak_minus As Float
Dim peak_center As Float
Dim peak_plus As Float
Dim peak_normalization As Float
Dim peak_curvature As Float
Dim peak_phase As Long
Dim peak_polarity As Long
Dim search_half_width As Float
Dim search_start As Float
Dim search_end As Float
Dim search_step As Float
Dim search_best_voltage As Float
Dim search_best_input As Float
Dim search_best_score As Float
Dim search_score As Float
Dim search_filtered_input As Float
Dim pid_max_step As Float
Dim raw_pid_error As Float
Dim pid_error_initialized As Long
Dim search_phase As Long
Dim search_settle_count As Long
Dim apd_counter_bit As Long
Dim apd_counter_value As Long
Dim apd_previous_count As Long
Dim apd_count_delta As Long
Dim apd_latest_rate As Float
Dim apd_filtered_rate As Float
Dim detector_mode_previous As Long
Dim pid_average_samples As Long
Dim pid_settle_samples As Long
Dim peak_sample_count As Long
Dim peak_sample_sum As Float

Function clamp_output_voltage(input_voltage) As Float
  If (input_voltage < FPAR_74) Then
    clamp_output_voltage = FPAR_74
  Else
    If (input_voltage > FPAR_75) Then
      clamp_output_voltage = FPAR_75
    Else
      clamp_output_voltage = input_voltage
    EndIf
  EndIf
EndFunction

Function output_voltage_to_bits(input_voltage) As Long
  Dim safe_voltage As Float
  If (input_voltage < FPAR_74) Then
    safe_voltage = FPAR_74
  Else
    If (input_voltage > FPAR_75) Then
      safe_voltage = FPAR_75
    Else
      safe_voltage = input_voltage
    EndIf
  EndIf
  output_voltage_to_bits = safe_voltage * 3276.7 + 32768
EndFunction

Function adc_bits_to_voltage(input_bits) As Float
  adc_bits_to_voltage = (input_bits - 32768) * FPAR_63 / 32768
EndFunction

Function feedback_input() As Float
  If (PAR_72 = 1) Then
    feedback_input = apd_latest_rate
  Else
    feedback_input = adc_bits_to_voltage(ADC(PAR_66))
  EndIf
EndFunction

Init:
  PAR_60 = 0
  PAR_61 = 0
  PAR_62 = 0
  PAR_63 = 0
  PAR_64 = 0
  If ((PAR_65 < 1) OR (PAR_65 > 8)) Then
    PAR_65 = 8
  EndIf
  If ((PAR_66 < 1) OR (PAR_66 > 8)) Then
    PAR_66 = 7
  EndIf
  PAR_67 = 805407
  PAR_68 = 0
  PAR_69 = 0
  PAR_70 = 0
  If ((PAR_71 <> 1) AND (PAR_71 <> -1)) Then
    PAR_71 = 1
  EndIf
  If ((PAR_72 <> 0) AND (PAR_72 <> 1)) Then
    PAR_72 = 0
  EndIf
  If ((PAR_73 < 1) OR (PAR_73 > 4)) Then
    PAR_73 = 1
  EndIf
  If (PAR_73 = 1) Then
    apd_counter_bit = 1
  Else
    If (PAR_73 = 2) Then
      apd_counter_bit = 2
    Else
      If (PAR_73 = 3) Then
        apd_counter_bit = 4
      Else
        apd_counter_bit = 8
      EndIf
    EndIf
  EndIf
  If ((PAR_74 < 1) OR (PAR_74 > 15)) Then
    PAR_74 = apd_counter_bit
  Else
    If ((PAR_74 And apd_counter_bit) = 0) Then
      PAR_74 = apd_counter_bit
    EndIf
  EndIf
  ' Counter hardware is not touched until this process is explicitly switched
  ' to APD mode. In the normal cavity-PD/fiber-APD combination slot 8 therefore
  ' has no access at all to the counter owned by slot 7.
  PAR_75 = 0
  PAR_76 = 0

  FPAR_60 = 0.0
  FPAR_61 = 0.5
  FPAR_62 = 0.0
  If ((FPAR_63 <= 0.0) OR (FPAR_63 > 10.0)) Then
    FPAR_63 = 10.0
  EndIf
  If ((FPAR_68 < 1.0) OR (FPAR_68 > 10000.0)) Then
    FPAR_68 = 20.0
  EndIf
  If ((FPAR_70 < 0.1) OR (FPAR_70 > FPAR_68 / 2.0)) Then
    FPAR_70 = FPAR_68 / 10.0
  EndIf
  If ((FPAR_72 < 0.01) OR (FPAR_72 > 5.0)) Then
    FPAR_72 = 0.5
  EndIf
  If ((FPAR_73 < 0.05) OR (FPAR_73 > 5.0)) Then
    FPAR_73 = 0.1
  EndIf
  If (FPAR_74 <> 0.0) Then
    FPAR_74 = 0.0
    FPAR_75 = 10.0
  EndIf
  If ((FPAR_75 < 0.1) OR (FPAR_75 > 10.0)) Then
    FPAR_74 = 0.0
    FPAR_75 = 10.0
  EndIf
  If ((FPAR_76 <= FPAR_74) OR (FPAR_76 >= FPAR_75)) Then
    FPAR_76 = (FPAR_74 + FPAR_75) / 2.0
  EndIf
  If ((FPAR_77 < 0.001) OR (FPAR_77 > (FPAR_75 - FPAR_74) / 4.0)) Then
    FPAR_77 = 0.01
  EndIf
  FPAR_69 = 0.0
  FPAR_71 = 0.0
  FPAR_78 = 0.0
  FPAR_79 = 0.0
  FPAR_80 = 0.0
  FPAR_39 = 0.0

  scan_index = 0
  scan_length = 0
  scan_settle_counter = 0
  scan_first_settle_events = 0
  scan_point_settle_events = 0
  scan_integration_events = 1
  scan_sample_count = 0
  scan_sample_sum = 0.0
  previous_voltage = 0.0
  pid_p = FPAR_64
  pid_i = FPAR_65
  pid_d = FPAR_66
  pid_setpoint = FPAR_67
  pid_rate = FPAR_68
  pid_dt = 1.0 / pid_rate
  filter_cutoff = FPAR_70
  filter_alpha = 6.2831853 * filter_cutoff / (pid_rate + 6.2831853 * filter_cutoff)
  dither_amplitude = FPAR_77
  peak_polarity = PAR_71
  peak_phase = 0
  search_phase = 0
  search_settle_count = 0
  pid_error = 0.0
  pid_previous_error = 0.0
  pid_integral = 0.0
  pid_origin = FPAR_76
  pid_bias = FPAR_76
  raw_input = 0.0
  filtered_input = 0.0
  If ((DATA_62[1] < 0.0) OR (DATA_62[1] > 10.0)) Then
    DATA_62[1] = 0.25
  EndIf
  If ((DATA_62[2] < 0.0) OR (DATA_62[2] > 1.0)) Then
    DATA_62[2] = 0.002
  EndIf
  If ((DATA_62[3] < 0.0001) OR (DATA_62[3] > FPAR_75 - FPAR_74)) Then
    DATA_62[3] = 0.01
  EndIf
  pid_max_step = DATA_62[3]
  If ((DATA_62[4] < 0.0001) OR (DATA_62[4] > 1.0)) Then
    DATA_62[4] = 0.01
  EndIf
  If ((DATA_62[9] < 1) OR (DATA_62[9] > 64)) Then
    DATA_62[9] = 8
  EndIf
  If ((DATA_62[10] < 0) OR (DATA_62[10] > 64)) Then
    DATA_62[10] = 2
  EndIf
  pid_average_samples = DATA_62[9]
  pid_settle_samples = DATA_62[10]
  peak_sample_count = 0
  peak_sample_sum = 0.0
  pid_error_initialized = 0
  detector_mode_previous = -1
  apd_counter_value = 0
  apd_previous_count = 0
  apd_count_delta = 0
  apd_latest_rate = 0.0
  apd_filtered_rate = 0.0
  DATA_63[1] = 0.0
  DATA_63[2] = 0.0
  DATA_63[3] = 0.0
  DATA_63[4] = apd_counter_value
  Processdelay = 30000000
  DAC(PAR_65, output_voltage_to_bits(0.0))

Event:
  If (PAR_68 >= 2000000000) Then
    PAR_68 = 0
  Else
    PAR_68 = PAR_68 + 1
  EndIf
  If (PAR_72 = 1) Then
    If (detector_mode_previous <> 1) Then
      Cnt_Enable(PAR_74 - apd_counter_bit)
      Cnt_SE_Diff(0)
      Cnt_Mode(PAR_73, 0)
      Cnt_Clear(apd_counter_bit)
      Cnt_Enable(PAR_74)
      apd_counter_value = Cnt_Read(PAR_73)
      apd_previous_count = apd_counter_value
      apd_count_delta = 0
      apd_latest_rate = 0.0
      apd_filtered_rate = 0.0
    Else
      apd_counter_value = Cnt_Read(PAR_73)
      apd_count_delta = apd_counter_value - apd_previous_count
      apd_previous_count = apd_counter_value
      apd_latest_rate = Abs(apd_count_delta) * 300000000.0 / Processdelay
      apd_filtered_rate = apd_filtered_rate + 0.2 * (apd_latest_rate - apd_filtered_rate)
    EndIf
    PAR_75 = Cnt_Get_Status(PAR_73)
    DATA_63[1] = apd_latest_rate
    DATA_63[2] = apd_filtered_rate
    DATA_63[3] = Abs(apd_count_delta)
    DATA_63[4] = apd_counter_value
  Else
    PAR_75 = 0
    DATA_63[1] = 0.0
    DATA_63[2] = 0.0
    DATA_63[3] = 0.0
    DATA_63[4] = 0.0
  EndIf
  detector_mode_previous = PAR_72

  If (PAR_60 = 2) Then
    DAC(PAR_65, output_voltage_to_bits(0.0))
    FPAR_60 = 0.0
    previous_voltage = 0.0
    pid_integral = 0.0
    pid_error = 0.0
    FPAR_69 = 0.0
    PAR_62 = 0
    PAR_63 = 0
    PAR_70 = 0
    PAR_60 = 0
    Processdelay = 30000000

  Else
    If (PAR_60 = 1) Then
      If (((PAR_63 = 3) OR (PAR_63 = 4)) OR (PAR_63 = 6)) Then
        PAR_64 = 3
        PAR_60 = 0
      Else
        If ((PAR_61 < 2) OR (PAR_61 > 10000)) Then
          PAR_64 = 1
          PAR_63 = -1
          PAR_60 = 0
        Else
          If ((FPAR_61 < 0.001) OR (FPAR_61 > 2.0)) Then
            PAR_64 = 2
            PAR_63 = -1
            PAR_60 = 0
          Else
            scan_length = PAR_61
            scan_index = 1
            scan_return_voltage = clamp_output_voltage(FPAR_60)
            scan_ramp_step = FPAR_61 / 10000.0
            ' Approach the first point smoothly but independently of a very slow scan.
            scan_approach_step = 2.0 / 10000.0
            scan_at_target = 0
            scan_settle_counter = 0
            scan_first_settle_events = DATA_62[1] * 10000.0
            scan_point_settle_events = DATA_62[2] * 10000.0
            scan_integration_events = DATA_62[4] * 10000.0
            If (scan_integration_events < 1) Then
              scan_integration_events = 1
            EndIf
            scan_sample_count = 0
            scan_sample_sum = 0.0
            PAR_62 = 0
            PAR_63 = 1
            PAR_64 = 0
            PAR_60 = 0
            Processdelay = 30000
            previous_voltage = clamp_output_voltage(FPAR_60)
          EndIf
        EndIf
      EndIf
    Else
      If (PAR_60 = 3) Then
        If ((PAR_63 = 1) OR (PAR_63 = 6)) Then
          PAR_64 = 3
          PAR_60 = 0
        Else
          If ((FPAR_68 < 1.0) OR (FPAR_68 > 10000.0)) Then
            PAR_64 = 4
            PAR_63 = -1
            PAR_60 = 0
          Else
            If ((FPAR_70 < 0.1) OR (FPAR_70 > FPAR_68 / 2.0)) Then
              PAR_64 = 5
              PAR_63 = -1
              PAR_60 = 0
            Else
              dither_amplitude = FPAR_77
              If ((dither_amplitude < 0.001) OR (dither_amplitude > (FPAR_75 - FPAR_74) / 4.0)) Then
                PAR_64 = 8
                PAR_63 = -1
                PAR_60 = 0
              Else
                pid_average_samples = DATA_62[9]
                pid_settle_samples = DATA_62[10]
                If ((pid_average_samples < 1) OR (pid_average_samples > 64)) Then
                  PAR_64 = 9
                  PAR_63 = -1
                  PAR_60 = 0
                Else
                  If ((pid_settle_samples < 0) OR (pid_settle_samples > 64)) Then
                    PAR_64 = 9
                    PAR_63 = -1
                    PAR_60 = 0
                  Else
                  pid_p = FPAR_64
                  pid_i = FPAR_65
                  pid_d = FPAR_66
                  pid_setpoint = FPAR_67
                  pid_rate = FPAR_68
                  pid_dt = 1.0 / pid_rate
                  filter_cutoff = FPAR_70
                  filter_alpha = 6.2831853 * filter_cutoff / (pid_rate + 6.2831853 * filter_cutoff)
                  peak_polarity = PAR_71
                  capture_voltage = FPAR_76
                If (capture_voltage < FPAR_74 + dither_amplitude) Then
                  capture_voltage = FPAR_74 + dither_amplitude
                EndIf
                If (capture_voltage > FPAR_75 - dither_amplitude) Then
                  capture_voltage = FPAR_75 - dither_amplitude
                EndIf
                  FPAR_76 = capture_voltage
                  search_half_width = FPAR_73
                If (search_half_width < 2.0 * dither_amplitude) Then
                  search_half_width = 2.0 * dither_amplitude
                EndIf
                If (search_half_width > (FPAR_75 - FPAR_74) / 2.0) Then
                  search_half_width = (FPAR_75 - FPAR_74) / 2.0
                EndIf
                  search_start = capture_voltage - search_half_width
                If (search_start < FPAR_74 + dither_amplitude) Then
                  search_start = FPAR_74 + dither_amplitude
                EndIf
                  search_end = capture_voltage + search_half_width
                If (search_end > FPAR_75 - dither_amplitude) Then
                  search_end = FPAR_75 - dither_amplitude
                EndIf
                ' Search at 0.05 V/s, independent of the PID update rate.
                search_step = 0.05 / 10000.0
                  search_phase = 0
                  search_settle_count = 0
                  pid_integral = 0.0
                  pid_error = 0.0
                  pid_previous_error = 0.0
                  pid_origin = capture_voltage
                  pid_bias = capture_voltage
                  pid_max_step = DATA_62[3]
                  pid_error_initialized = 0
                  peak_sample_count = 0
                  peak_sample_sum = 0.0
                  capture_step = FPAR_72 * pid_dt
                  target_voltage = clamp_output_voltage(FPAR_60)
                  PAR_63 = 4
                If (target_voltage < search_start - capture_step) Then
                  PAR_70 = 1
                Else
                  If (target_voltage > search_start + capture_step) Then
                    PAR_70 = -1
                  Else
                    PAR_70 = 0
                  EndIf
                EndIf
                  Processdelay = 300000000 / pid_rate
                  PAR_64 = 0
                  PAR_60 = 0
                  EndIf
                EndIf
              EndIf
            EndIf
          EndIf
        EndIf
      Else
        If (PAR_60 = 4) Then
          If ((PAR_63 = 3) OR (PAR_63 = 4)) Then
            If (PAR_63 = 4) Then
              target_voltage = clamp_output_voltage(FPAR_60)
            Else
              target_voltage = pid_bias
            EndIf
            DAC(PAR_65, output_voltage_to_bits(target_voltage))
            FPAR_60 = target_voltage
            FPAR_76 = target_voltage
            previous_voltage = target_voltage
            PAR_63 = 0
            PAR_70 = 0
            pid_integral = 0.0
            pid_error = 0.0
            FPAR_69 = 0.0
            Processdelay = 30000000
          EndIf
          PAR_60 = 0
        Else
          If (PAR_60 = 5) Then
            If ((PAR_63 = 3) OR (PAR_63 = 4)) Then
              If ((FPAR_68 >= 1.0) AND (FPAR_68 <= 10000.0)) Then
                If ((FPAR_70 >= 0.1) AND (FPAR_70 <= FPAR_68 / 2.0)) Then
                  pid_p = FPAR_64
                  pid_i = FPAR_65
                  pid_d = FPAR_66
                  pid_setpoint = FPAR_67
                  pid_rate = FPAR_68
                  pid_dt = 1.0 / pid_rate
                  filter_cutoff = FPAR_70
                  filter_alpha = 6.2831853 * filter_cutoff / (pid_rate + 6.2831853 * filter_cutoff)
                  dither_amplitude = FPAR_77
                  peak_polarity = PAR_71
                  pid_origin = pid_bias
                  pid_integral = 0.0
                  pid_previous_error = 0.0
                  pid_max_step = DATA_62[3]
                  pid_average_samples = DATA_62[9]
                  pid_settle_samples = DATA_62[10]
                  peak_sample_count = 0
                  peak_sample_sum = 0.0
                  If (PAR_63 = 3) Then
                    Processdelay = 300000000 / (pid_rate * 3.0 * (pid_average_samples + pid_settle_samples))
                  Else
                    Processdelay = 300000000 / pid_rate
                  EndIf
                  PAR_64 = 0
                Else
                  PAR_64 = 5
                EndIf
              Else
                PAR_64 = 4
              EndIf
            EndIf
            PAR_60 = 0
          Else
            If (PAR_63 = 1) Then
              If (scan_at_target = 1) Then
                If (((scan_index = 1) AND (scan_settle_counter < scan_first_settle_events)) OR ((scan_index > 1) AND (scan_settle_counter < scan_point_settle_events))) Then
                  scan_settle_counter = scan_settle_counter + 1
                Else
                  If (scan_sample_count < scan_integration_events) Then
                    FPAR_62 = feedback_input()
                    scan_sample_sum = scan_sample_sum + FPAR_62
                    scan_sample_count = scan_sample_count + 1
                  Else
                    FPAR_62 = scan_sample_sum / scan_sample_count
                    FPAR_71 = FPAR_62
                    DATA_61[scan_index] = FPAR_62
                    DATA_64[scan_index] = FPAR_62
                    PAR_62 = scan_index
                    scan_index = scan_index + 1
                    scan_settle_counter = 0
                    scan_sample_count = 0
                    scan_sample_sum = 0.0
                    If (scan_index > scan_length) Then
                      ' Keep the scan active until the DAC has returned smoothly
                      ' to the target selected before the scan.
                      PAR_63 = 6
                    Else
                      scan_at_target = 0
                      target_voltage = clamp_output_voltage(DATA_60[scan_index])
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
                      DAC(PAR_65, output_voltage_to_bits(previous_voltage))
                      FPAR_60 = previous_voltage
                    EndIf
                  EndIf
                EndIf
              Else
                target_voltage = clamp_output_voltage(DATA_60[scan_index])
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
                DAC(PAR_65, output_voltage_to_bits(previous_voltage))
                FPAR_60 = previous_voltage
              EndIf
            Else
              If (PAR_63 = 4) Then
                target_voltage = clamp_output_voltage(FPAR_60)
                If (search_phase = 0) Then
                  capture_step = FPAR_72 * pid_dt
                  If (target_voltage < search_start - capture_step) Then
                    target_voltage = target_voltage + capture_step
                    PAR_70 = 1
                  Else
                    If (target_voltage > search_start + capture_step) Then
                      target_voltage = target_voltage - capture_step
                      PAR_70 = -1
                    Else
                      target_voltage = search_start
                      PAR_70 = 1
                    EndIf
                  EndIf
                  DAC(PAR_65, output_voltage_to_bits(target_voltage))
                  FPAR_60 = target_voltage
                  previous_voltage = target_voltage
                  raw_input = feedback_input()
                  FPAR_62 = raw_input
                  FPAR_71 = raw_input
                  If (target_voltage = search_start) Then
                    search_filtered_input = raw_input
                    search_best_input = raw_input
                    search_best_voltage = search_start
                    search_best_score = peak_polarity * raw_input
                    search_phase = 1
                    Processdelay = 30000
                  EndIf
                Else
                  If (search_phase = 1) Then
                    raw_input = feedback_input()
                    search_filtered_input = search_filtered_input + 0.05 * (raw_input - search_filtered_input)
                    FPAR_62 = raw_input
                    FPAR_71 = search_filtered_input
                    search_score = peak_polarity * search_filtered_input
                    If (search_score > search_best_score) Then
                      search_best_score = search_score
                      search_best_input = search_filtered_input
                      search_best_voltage = target_voltage
                    EndIf
                    target_voltage = target_voltage + search_step
                    If (target_voltage >= search_end) Then
                      target_voltage = search_end
                      search_phase = 2
                      PAR_70 = -1
                    EndIf
                    DAC(PAR_65, output_voltage_to_bits(target_voltage))
                    FPAR_60 = target_voltage
                    previous_voltage = target_voltage
                  Else
                    If (search_phase = 2) Then
                      capture_step = FPAR_72 / 10000.0
                      If (target_voltage < search_best_voltage - capture_step) Then
                        target_voltage = target_voltage + capture_step
                        PAR_70 = 1
                      Else
                        If (target_voltage > search_best_voltage + capture_step) Then
                          target_voltage = target_voltage - capture_step
                          PAR_70 = -1
                        Else
                          target_voltage = search_best_voltage
                          search_phase = 3
                          search_settle_count = 0
                          PAR_70 = 0
                        EndIf
                      EndIf
                      DAC(PAR_65, output_voltage_to_bits(target_voltage))
                      FPAR_60 = target_voltage
                      previous_voltage = target_voltage
                      raw_input = feedback_input()
                      FPAR_62 = raw_input
                      FPAR_71 = raw_input
                    Else
                      raw_input = feedback_input()
                      FPAR_62 = raw_input
                      FPAR_71 = raw_input
                      search_settle_count = search_settle_count + 1
                      If (search_settle_count >= 2000) Then
                        capture_voltage = search_best_voltage
                        FPAR_76 = capture_voltage
                        pid_setpoint = search_best_input
                        FPAR_67 = pid_setpoint
                        filtered_input = raw_input
                        pid_origin = capture_voltage
                        pid_bias = capture_voltage
                        peak_phase = 0
                        peak_sample_count = 0
                        peak_sample_sum = 0.0
                        target_voltage = capture_voltage - dither_amplitude
                        DAC(PAR_65, output_voltage_to_bits(target_voltage))
                        FPAR_60 = target_voltage
                        previous_voltage = target_voltage
                        PAR_63 = 3
                        PAR_70 = -1
                        Processdelay = 300000000 / (pid_rate * 3.0 * (pid_average_samples + pid_settle_samples))
                      EndIf
                    EndIf
                  EndIf
                EndIf
              Else
                If (PAR_63 = 3) Then
                  raw_input = feedback_input()
                  peak_sample_count = peak_sample_count + 1
                  If (peak_sample_count > pid_settle_samples) Then
                    peak_sample_sum = peak_sample_sum + raw_input
                  EndIf
                  If (peak_sample_count >= pid_settle_samples + pid_average_samples) Then
                    raw_input = peak_sample_sum / pid_average_samples
                    peak_sample_count = 0
                    peak_sample_sum = 0.0
                    If (peak_phase = 0) Then
                    peak_minus = raw_input
                    FPAR_79 = peak_minus
                    target_voltage = pid_bias
                    DAC(PAR_65, output_voltage_to_bits(target_voltage))
                    FPAR_60 = target_voltage
                    previous_voltage = target_voltage
                    peak_phase = 1
                    PAR_70 = 0
                  Else
                    If (peak_phase = 1) Then
                      peak_center = raw_input
                      FPAR_80 = peak_center
                      FPAR_62 = peak_center
                      filtered_input = filtered_input + filter_alpha * (peak_center - filtered_input)
                      FPAR_71 = filtered_input
                      target_voltage = pid_bias + dither_amplitude
                      DAC(PAR_65, output_voltage_to_bits(target_voltage))
                      FPAR_60 = target_voltage
                      previous_voltage = target_voltage
                      peak_phase = 2
                      PAR_70 = 1
                    Else
                      peak_plus = raw_input
                      FPAR_39 = peak_plus
                      peak_normalization = pid_setpoint
                      If (peak_normalization < 0.0) Then
                        peak_normalization = -peak_normalization
                      EndIf
                      If (peak_normalization < 0.001) Then
                        peak_normalization = 0.001
                      EndIf
                      raw_pid_error = peak_polarity * (peak_plus - peak_minus) / (2.0 * dither_amplitude * peak_normalization)
                      If (pid_error_initialized = 0) Then
                        pid_error = raw_pid_error
                        ' Start the derivative history at the measured error.
                        ' Otherwise a non-zero D gain interprets lock
                        ' acquisition as a full-scale error step and kicks
                        ' the cavity bias on the first update.
                        pid_previous_error = raw_pid_error
                        pid_error_initialized = 1
                      Else
                        pid_error = pid_error + filter_alpha * (raw_pid_error - pid_error)
                      EndIf
                      peak_curvature = peak_polarity * (peak_plus + peak_minus - 2.0 * peak_center) / peak_normalization
                      FPAR_69 = pid_error
                      FPAR_78 = peak_curvature
                      pid_candidate_integral = pid_integral + pid_error * pid_dt
                      pid_previous_integral = pid_integral
                      pid_derivative = (pid_error - pid_previous_error) / pid_dt
                      pid_unclamped_output = pid_origin + pid_p * pid_error + pid_i * pid_candidate_integral + pid_d * pid_derivative
                      If (pid_unclamped_output < FPAR_74 + dither_amplitude) Then
                        pid_bias = FPAR_74 + dither_amplitude
                        If (pid_i * pid_error >= 0.0) Then
                          pid_integral = pid_candidate_integral
                        EndIf
                      Else
                        If (pid_unclamped_output > FPAR_75 - dither_amplitude) Then
                          pid_bias = FPAR_75 - dither_amplitude
                          If (pid_i * pid_error <= 0.0) Then
                            pid_integral = pid_candidate_integral
                          EndIf
                        Else
                          pid_bias = pid_unclamped_output
                          pid_integral = pid_candidate_integral
                        EndIf
                      EndIf
                      If (pid_bias > FPAR_76 + pid_max_step) Then
                        pid_bias = FPAR_76 + pid_max_step
                        pid_integral = pid_previous_integral
                      Else
                        If (pid_bias < FPAR_76 - pid_max_step) Then
                          pid_bias = FPAR_76 - pid_max_step
                          pid_integral = pid_previous_integral
                        EndIf
                      EndIf
                      pid_previous_error = pid_error
                      FPAR_76 = pid_bias
                      target_voltage = pid_bias - dither_amplitude
                      DAC(PAR_65, output_voltage_to_bits(target_voltage))
                      FPAR_60 = target_voltage
                      previous_voltage = target_voltage
                      peak_phase = 0
                      PAR_70 = -1
                    EndIf
                  EndIf
                  EndIf
                Else
                  If (PAR_63 = 6) Then
                    target_voltage = scan_return_voltage
                    If (previous_voltage < target_voltage - scan_approach_step) Then
                      previous_voltage = previous_voltage + scan_approach_step
                    Else
                      If (previous_voltage > target_voltage + scan_approach_step) Then
                        previous_voltage = previous_voltage - scan_approach_step
                      Else
                        previous_voltage = target_voltage
                        PAR_63 = 2
                        Processdelay = 30000000
                      EndIf
                    EndIf
                    DAC(PAR_65, output_voltage_to_bits(previous_voltage))
                    FPAR_60 = previous_voltage
                    FPAR_62 = feedback_input()
                    FPAR_71 = FPAR_62
                  Else
                    target_voltage = clamp_output_voltage(FPAR_60)
                    If (target_voltage <> previous_voltage) Then
                      DAC(PAR_65, output_voltage_to_bits(target_voltage))
                      previous_voltage = target_voltage
                    EndIf
                    FPAR_60 = target_voltage
                    FPAR_62 = feedback_input()
                    FPAR_71 = FPAR_62
                  EndIf
                EndIf
              EndIf
            EndIf
          EndIf
        EndIf
      EndIf
    EndIf
  EndIf

Finish:
  DAC(PAR_65, output_voltage_to_bits(0.0))
  FPAR_60 = 0.0
  FPAR_69 = 0.0
  FPAR_71 = 0.0
  PAR_63 = 0
