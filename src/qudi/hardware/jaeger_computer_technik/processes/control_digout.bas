'<ADbasic Header, Headerversion 001.001>
' Process_Number                 = 10
' Initial_Processdelay           = 3000
' Eventsource                    = Timer
' Control_long_Delays_for_Stop   = No
' Priority                       = High
' Version                        = 1
' ADbasic_Version                = 6.3.1
' Optimize                       = Yes
' Optimize_Level                 = 1
' Stacksize                      = 1000
' Info_Last_Save                 = QINU  QINU\yy3
'<Header End>
#Include ADwinGoldII.inc

Sub WriteSwitchOutput(port, level)
  ' PAR_25 stores the scan clock DIO + 1, or zero when no clock is reserved.
  If (((level = 0) Or (level = 1)) And (port + 1 <> PAR_25)) Then
    Digout(port, level)
  EndIf
EndSub

Init:
  Conf_DIO(0001b)
  ' Release all outputs on startup. The host claims configured ports only.
  ' PAR_1..7 map to DIO 1..7; PAR_8 maps to DIO 0.
  ' 0 = drive low, 1 = drive high, 2 = leave output untouched.
  PAR_1 = 2
  PAR_2 = 2
  PAR_3 = 2
  PAR_4 = 2
  PAR_5 = 2
  PAR_6 = 2
  PAR_7 = 2
  PAR_8 = 2
  PAR_26 = (Digin_Word1() And 65280) / 256
  PAR_27 = 1  ' Host startup handshake: released outputs are ready.

Event:
  WriteSwitchOutput(1, PAR_1)
  WriteSwitchOutput(2, PAR_2)
  WriteSwitchOutput(3, PAR_3)
  WriteSwitchOutput(4, PAR_4)
  WriteSwitchOutput(5, PAR_5)
  WriteSwitchOutput(6, PAR_6)
  WriteSwitchOutput(7, PAR_7)
  WriteSwitchOutput(0, PAR_8)
  ' Return DIO 8-15 as bits 0-7 of PAR_26.
  PAR_26 = (Digin_Word1() And 65280) / 256
  
Finish:
  PAR_27 = 0
  ' Only claimed outputs are reset. Released and clock outputs stay untouched.
  If ((PAR_1 = 0) Or (PAR_1 = 1)) Then
    WriteSwitchOutput(1, 0)
  EndIf
  If ((PAR_2 = 0) Or (PAR_2 = 1)) Then
    WriteSwitchOutput(2, 0)
  EndIf
  If ((PAR_3 = 0) Or (PAR_3 = 1)) Then
    WriteSwitchOutput(3, 0)
  EndIf
  If ((PAR_4 = 0) Or (PAR_4 = 1)) Then
    WriteSwitchOutput(4, 0)
  EndIf
  If ((PAR_5 = 0) Or (PAR_5 = 1)) Then
    WriteSwitchOutput(5, 0)
  EndIf
  If ((PAR_6 = 0) Or (PAR_6 = 1)) Then
    WriteSwitchOutput(6, 0)
  EndIf
  If ((PAR_7 = 0) Or (PAR_7 = 1)) Then
    WriteSwitchOutput(7, 0)
  EndIf
  If ((PAR_8 = 0) Or (PAR_8 = 1)) Then
    WriteSwitchOutput(0, 0)
  EndIf
