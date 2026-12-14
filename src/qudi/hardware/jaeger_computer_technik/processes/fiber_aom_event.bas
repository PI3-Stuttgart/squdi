'<ADbasic Header, Headerversion 001.001>
' Process_Number                 = 11
' Initial_Processdelay           = 1000
' Eventsource                    = External
' External_Address               = C0000DCH
' External_Mask                  = 1H
' External_Value                 = 0
' External_Operation             = not_equal
' Control_long_Delays_for_Stop   = No
' Priority                       = High
' Version                        = 1
' ADbasic_Version                = 6.3.1
' Optimize                       = Yes
' Optimize_Level                 = 1
' Stacksize                      = 1000
' Info_Last_Save                 = Qudi fiber AOM event
'<Header End>
#Include ADwinGoldII.inc

Dim delay_ticks As Long
Dim off_ticks As Long

Init:
  PAR_35 = 118209
  Event_Enable(0)
  Event_Config(0, 1, 1)
  Reset_Event

Event:
  Event_Enable(0)
  If ((PAR_80 = 1) AND (PAR_37 = 1)) Then
    PAR_38 = PAR_38 + 1
    If (FPAR_36 > 0.00001) Then
      ' Long trigger delays run in the background without blocking T11.
      PAR_37 = 2
      FPAR_38 = 0.0
    Else
      If (FPAR_36 > 0.0) Then
        delay_ticks = FPAR_36 * 100000000.0
        If (delay_ticks < 10) Then
          delay_ticks = 10
        EndIf
        CPU_Sleep(delay_ticks)
      EndIf
      If (FPAR_37 <= 0.00001) Then
        ' CPU_Sleep uses 10 ns units. 1 us is 100 ticks. Keep this
        ' high-priority wait bounded and the writes adjacent to it.
        off_ticks = FPAR_37 * 100000000.0
        If (off_ticks < 10) Then
          off_ticks = 10
        EndIf
        Digout(7, 0)
        CPU_Sleep(off_ticks)
        Digout(7, 1)
        ' The short pulse has already ended before the low-priority PID resumes.
        If (PAR_80 = 1) Then
          Event_Enable(10000b)
        EndIf
      Else
        Digout(7, 0)
        PAR_58 = 1
        PAR_39 = 0
        FPAR_38 = 0.0
        PAR_37 = 3
      EndIf
    EndIf
  EndIf

Finish:
  Event_Enable(0)
  Digout(7, 1)
  PAR_39 = 1
  PAR_58 = 0

