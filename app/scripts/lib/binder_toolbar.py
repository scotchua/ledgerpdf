"""Helpers for the desktop binder review row.

Find, Edit PDF, PDF tools and Review binder sit directly in the row. Every
other PDF command (Edit a separate copy, Compare pages, Inspect PDF, PDF title/language, Fill a form,
Create a fillable PDF, Crop page, Extract pages, OCR copy, Redact a copy, Locate original) is a menu item inside
PDF tools and keeps its old class name, so scripts find it by the same selector
once the menu is open. Touch paths (the Tools sheet and the touch navigation)
are unchanged.
"""

PDF_TOOLS_TRIGGER = '.binder-review-bar .pdf-tools-trigger'
PDF_TOOLS_MENU = '.pdf-tools-menu'


def open_pdf_tools(page):
    """Open the PDF tools menu (if closed) and return its locator."""
    trigger = page.locator(PDF_TOOLS_TRIGGER)
    if trigger.get_attribute('aria-expanded') != 'true':
        trigger.click()
    menu = page.locator(PDF_TOOLS_MENU)
    menu.wait_for()
    return menu


def pdf_tool(page, selector):
    """Open PDF tools and return the menu item matching the old trigger class."""
    return open_pdf_tools(page).locator(selector)


def click_pdf_tool(page, selector):
    pdf_tool(page, selector).click()


MOVED_COMMANDS = {
    '.edit-copy-trigger', '.pdf-ocr-batch-trigger',
    '.compare-trigger', '.doc-intel-trigger', '.pdf-accessibility-trigger', '.document-properties-trigger',
    '.form-copy-trigger', '.form-author-trigger', '.crop-pages-trigger', '.extract-pages-trigger', '.searchable-copy-trigger',
    '.redaction-copy-trigger', '.locate-original-trigger',
}


def click_command(page, selector):
    """Click a desktop entry control: through PDF tools if it moved, else directly."""
    if selector in MOVED_COMMANDS:
        click_pdf_tool(page, selector)
    else:
        page.locator(selector).click()


def focus_pdf_tool(page, selector):
    """Open PDF tools from the keyboard and focus an item without the mouse."""
    trigger = page.locator(PDF_TOOLS_TRIGGER)
    trigger.focus()
    page.keyboard.press('ArrowDown')
    item = page.locator(PDF_TOOLS_MENU).locator(selector)
    item.wait_for()
    item.focus()
    return item
