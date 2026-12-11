from django import forms
from .models import MessageTemplate, WhatsAppConfig


INPUT_CLS = "w-full h-9 px-3 text-xs rounded-md border border-input bg-background text-foreground focus:outline-none focus:ring-2 focus:ring-primary/30"
SELECT_CLS = "w-full h-9 px-2.5 text-xs rounded-md border border-input bg-background text-foreground"
CHECK_CLS = "h-4 w-4 rounded border-input text-primary focus:ring-primary/40 cursor-pointer"


class WhatsAppConfigForm(forms.ModelForm):
    class Meta:
        model = WhatsAppConfig
        fields = [
            'is_enabled',
            'dispatch_mode',
            'provider',
            'bridge_endpoint',
            'bridge_token',
            'default_country_code',
            'notify_emergency_contact',
        ]
        widgets = {
            'is_enabled': forms.CheckboxInput(attrs={'class': CHECK_CLS}),
            'dispatch_mode': forms.Select(attrs={'class': SELECT_CLS}),
            'provider': forms.Select(attrs={'class': SELECT_CLS}),
            'bridge_endpoint': forms.TextInput(attrs={
                'class': INPUT_CLS,
                'placeholder': 'http://127.0.0.1:3000',
            }),
            'bridge_token': forms.PasswordInput(render_value=True, attrs={
                'class': INPUT_CLS,
                'placeholder': 'Optional shared secret token (leave blank if unused)',
            }),
            'default_country_code': forms.TextInput(attrs={
                'class': INPUT_CLS,
                'placeholder': '91',
            }),
            'notify_emergency_contact': forms.CheckboxInput(attrs={'class': CHECK_CLS}),
        }


class MessageTemplateForm(forms.ModelForm):
    class Meta:
        model = MessageTemplate
        fields = ['delivery_mode', 'body_template']
        widgets = {
            'delivery_mode': forms.Select(attrs={'class': SELECT_CLS}),
            'body_template': forms.Textarea(attrs={
                'class': 'w-full px-3 py-2 text-xs rounded-md border border-input bg-background text-foreground font-mono leading-relaxed focus:outline-none focus:ring-2 focus:ring-primary/30',
                'rows': 6,
            }),
        }
