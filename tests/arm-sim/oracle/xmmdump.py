import gdb
gdb.execute('break *0x401468', to_string=True)
gdb.execute('run', to_string=True)
gdb.execute('stepi', to_string=True)
print('AFTER movq:', repr(str(gdb.parse_and_eval('$xmm0'))))
gdb.execute('stepi', to_string=True)
print('AFTER pinsrq:', repr(str(gdb.parse_and_eval('$xmm0'))))
