"""Local human review of one pre-input frame. No disk or network access required."""
import json
import sys
import tkinter as tk


class Review(tk.Tk):
    def readprofile(self, *args):
        pass  # Never load startup scripts from the working directory or home.


def review():
    message = json.loads(sys.stdin.buffer.readline())
    root = Review()
    root.title("vSphere installer approval")
    frame = tk.PhotoImage(data=sys.stdin.buffer.read(), format="png")
    tk.Label(root, text=message).pack()
    tk.Label(root, image=frame).pack()
    confirmed = tk.BooleanVar()
    tk.Checkbutton(root, variable=confirmed, text=(
        "I verified the account, empty masked field, visible focus, US layout, Caps Lock off and exclusive control."
    )).pack()
    approved = False

    def approve():
        nonlocal approved
        if confirmed.get():
            approved = True
            root.quit()

    tk.Button(root, text="Reject", command=root.quit).pack(side="left")
    tk.Button(root, text="Authorize this field once", command=approve).pack(side="right")
    root.protocol("WM_DELETE_WINDOW", root.quit)
    root.update_idletasks()
    if root.winfo_reqwidth() > root.winfo_screenwidth() or root.winfo_reqheight() + 80 > root.winfo_screenheight():
        return False
    root.after(55000, root.quit)
    root.mainloop()
    return approved


if __name__ == "__main__" and review():
    sys.stdout.buffer.write(b"approved")
