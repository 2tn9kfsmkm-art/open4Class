from ui import tokens


def test_auxiliary_contrast_follows_theme(monkeypatch):
    for color, expected in (('#16478B', '#FFFFFF'), ('#FFEA90', '#000000')):
        monkeypatch.setattr(tokens, 'COLORS', {**tokens.COLORS, **tokens.derive_palette(color)})
        assert tokens.render('@ink') == expected
        assert tokens.contrast_ink(tokens.render('@ink-accent')) == '#FFFFFF'
        assert '@' not in tokens.render('@ink-hover @ink-pressed')
