from unicodedata import category

from django.core.exceptions import ValidationError


class PasswordCharacterTypesValidator:
    def validate(self, password, user=None):
        character_types = {category(character) for character in password}
        count = sum((
            "Nd" in character_types,
            "Lu" in character_types,
            "Ll" in character_types,
            any(kind.startswith(("P", "S")) for kind in character_types),
        ))
        if count < 3:
            raise ValidationError(self.get_help_text(), code="password_too_few_character_types")

    def get_help_text(self):
        return "密码须包含数字、大写字母、小写字母、特殊字符中的至少三类。"
