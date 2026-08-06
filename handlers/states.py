from aiogram.fsm.state import State, StatesGroup

class SheetStates(StatesGroup):
    waiting_for_sheet_name = State()