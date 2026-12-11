from django import forms


INPUT_BASE_CLASSES = (
    "flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 "
    "text-xs font-medium shadow-sm transition-colors placeholder:text-muted-foreground "
    "focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring "
    "focus:border-primary disabled:cursor-not-allowed disabled:opacity-50"
)

TEXTAREA_BASE_CLASSES = (
    "flex min-h-[76px] w-full rounded-md border border-input bg-background px-3 py-2 "
    "text-xs font-medium shadow-sm transition-colors placeholder:text-muted-foreground "
    "focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring "
    "focus:border-primary disabled:cursor-not-allowed disabled:opacity-50"
)

SELECT_BASE_CLASSES = "w-full h-9 text-xs font-medium"

CHECKBOX_BASE_CLASSES = (
    "w-4 h-4 rounded border-input text-primary focus:ring-primary cursor-pointer"
)

FILE_BASE_CLASSES = (
    "flex w-full rounded-md border border-input bg-background px-3 py-1.5 text-xs "
    "file:mr-3 file:rounded file:border-0 file:bg-primary/10 file:px-2.5 file:py-1 "
    "file:text-xs file:font-semibold file:text-primary hover:file:bg-primary/20 cursor-pointer"
)


class TailwindStyledFormMixin:
    """
    Applies the project's Tailwind + searchable-select design tokens uniformly
    to every Django form field widget.
    """

    def _apply_tailwind_classes(self):
        for name, field in self.fields.items():
            widget = field.widget
            existing = widget.attrs.get("class", "")
            has_error = bool(self.is_bound and self._errors and name in self._errors)

            if isinstance(widget, forms.HiddenInput):
                continue
            elif isinstance(widget, (forms.CheckboxInput,)):
                base = CHECKBOX_BASE_CLASSES
            elif isinstance(widget, forms.CheckboxSelectMultiple):
                base = CHECKBOX_BASE_CLASSES
            elif isinstance(widget, forms.Textarea):
                base = TEXTAREA_BASE_CLASSES
            elif isinstance(widget, (forms.Select, forms.SelectMultiple)):
                base = SELECT_BASE_CLASSES
            elif isinstance(widget, (forms.FileInput, forms.ClearableFileInput)):
                base = FILE_BASE_CLASSES
            else:
                base = INPUT_BASE_CLASSES

            if isinstance(widget, forms.DateInput):
                widget.input_type = "date"
            elif isinstance(widget, forms.TimeInput):
                widget.input_type = "time"
            elif isinstance(widget, forms.DateTimeInput):
                widget.input_type = "datetime-local"

            error_cls = " border-destructive focus-visible:ring-destructive" if has_error else ""
            combined = f"{base}{error_cls} {existing}".strip()
            widget.attrs["class"] = " ".join(dict.fromkeys(combined.split()))

            if not widget.attrs.get("placeholder") and isinstance(
                widget, (forms.TextInput, forms.EmailInput, forms.NumberInput, forms.PasswordInput, forms.Textarea)
            ):
                if field.label:
                    widget.attrs["placeholder"] = f"Enter {str(field.label).lower()}..."

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._apply_tailwind_classes()

    def full_clean(self):
        super().full_clean()
        self._apply_tailwind_classes()


class StyledModelForm(TailwindStyledFormMixin, forms.ModelForm):
    """Base ModelForm with consistent Tailwind styling."""


class StyledForm(TailwindStyledFormMixin, forms.Form):
    """Base Form with consistent Tailwind styling."""


def attach_quick_add(field, url, label, *, size="lg", unit_selector=None):
    """Configure inline '+ Add New ...' nested modal attributes on an important choice field."""
    if field is None or not url:
        return
    field.widget.attrs["data-quick-add-url"] = url
    field.widget.attrs["data-quick-add-label"] = label
    field.widget.attrs["data-quick-add-size"] = size
    if unit_selector:
        field.widget.attrs["data-quick-add-unit-selector"] = unit_selector
    else:
        field.widget.attrs.pop("data-quick-add-unit-selector", None)
