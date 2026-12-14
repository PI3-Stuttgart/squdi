'<ADbasic Header, Headerversion 001.001>
' Process_Number                 = 12
' Initial_Processdelay           = 30000
' Eventsource                    = Timer
' Control_long_Delays_for_Stop   = No
' Priority                       = Low
' Priority_Low_Level             = 2
' Version                        = 1
' ADbasic_Version                = 6.3.1
' Optimize                       = Yes
' Optimize_Level                 = 1
' Stacksize                      = 1000
' Info_Last_Save                 = Qudi fiber AOM timer
'<Header End>
#Include ADwinGoldII.inc

Dim timed_state As Long
Dim started_at As Long
Dim elapsed_ticks As Float
Dim off_ticks As Long

Init:
  ' DIO direction is configured by the shared installation, not here.
  PAR_36 = 128209
  timed_state = 0
  PAR_37 = 0
  PAR_58 = 0
  PAR_59 = 0
  PAR_38 = 0
  PAR_39 = 1
  FPAR_38 = 0.0
  Digout(7, 1)
  Processdelay = 30000

Event:
  If (PAR_80 = 0) Then
    If (PAR_37 <> 0) Then
      Event_Enable(0)
    EndIf
    PAR_37 = 0
    PAR_58 = 0
    timed_state = 0
    FPAR_38 = 0.0
    If (PAR_34 <> PAR_39) Then
      Digout(7, PAR_34)
      PAR_39 = PAR_34
    EndIf
  Else
    If (PAR_37 = 0) Then
      PAR_37 = 1
      timed_state = 0
      Digout(7, 1)
      PAR_39 = 1
      Event_Enable(10000b)
    Else
      If ((PAR_37 = 2) OR (PAR_37 = 3)) Then
        If (timed_state <> PAR_37) Then
          timed_state = PAR_37
          started_at = Read_Timer()
        EndIf
        ' The T11 timer wraps every 2^32 ticks, longer than the 10 s limit.
        elapsed_ticks = Read_Timer() - started_at
        If (elapsed_ticks < 0.0) Then
          elapsed_ticks = elapsed_ticks + 4294967296.0
        EndIf
        FPAR_38 = elapsed_ticks / 300000000.0
      Else
        timed_state = 0
      EndIf
      If (PAR_37 = 2) Then
        If (FPAR_38 >= FPAR_36) Then
          PAR_58 = 1
          PAR_39 = 0
          PAR_37 = 3
          FPAR_38 = 0.0
          If (FPAR_37 <= 0.00001) Then
            off_ticks = FPAR_37 * 100000000.0
            If (off_ticks < 10) Then
              off_ticks = 10
            EndIf
            Digout(7, 0)
            CPU_Sleep(off_ticks)
            Digout(7, 1)
            PAR_39 = 1
            PAR_58 = 0
            PAR_37 = 1
            timed_state = 0
            Event_Enable(10000b)
          Else
            Digout(7, 0)
            started_at = Read_Timer()
            timed_state = 3
          EndIf
        EndIf
      Else
        If (PAR_37 = 3) Then
          If (FPAR_38 >= FPAR_37) Then
            Digout(7, 1)
            PAR_39 = 1
            PAR_58 = 0
            PAR_59 = 1
            PAR_37 = 1
            timed_state = 0
            FPAR_38 = 0.0
            Event_Enable(10000b)
          EndIf
        EndIf
      EndIf
    EndIf
  EndIf

Finish:
  Event_Enable(0)
  Digout(7, 1)
  PAR_39 = 1
  PAR_58 = 0

