from pywinauto import Application

app = Application(backend="uia").connect(title="카카오톡", found_index=0)
win = app.window(title="카카오톡", found_index=0)
win.print_control_identifiers(depth=3)