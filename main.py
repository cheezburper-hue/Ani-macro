"""Animon Shiny Hunter. Start with run.bat, or: python main.py"""
import sys

from PySide6.QtWidgets import QApplication

import logger


def main():
    logger.setup()
    app = QApplication(sys.argv)
    from gui import Window
    window = Window()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
