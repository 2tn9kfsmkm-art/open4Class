"""视觉 token：颜色与字号只在这里定义，QSS 里用 `@名字` 引用。

设计原则（HANDOFF §7.6）：
    - 深红 = 品牌 / 主操作
    - 琥珀金 = 次强调（倒计时数字、徽标）
    - 灰阶 = 90% 的内容
    - 语义色 = 状态提示（成功/警告/危险/信息）

QSS 里写 `color: @primary;`，由 `render()` 替换成实际值；
以后换色只改这一个文件，不用全项目搜索替换。
"""

COLORS = {
    # 品牌主色
    'primary': '#9B0D14',
    'primary-hover': '#8A0B12',
    'primary-pressed': '#790910',
    'primary-deep': '#5C070C',
    'primary-soft': '#F5E8E9',
    'primary-tint': '#FEFAFA',
    'primary-muted': '#E8C8CA',
    # 次强调
    'accent': '#C9A227',
    # 中性灰阶
    'neutral-50': '#FAFAFA',
    'neutral-100': '#F2F2F2',
    'neutral-150': '#F0F0F0',
    'neutral-200': '#DDDDDD',
    'neutral-250': '#EEEEEE',
    'neutral-300': '#CCCCCC',
    'neutral-500': '#9E9E9E',
    'neutral-600': '#888888',
    'neutral-650': '#666666',
    'neutral-800': '#333333',
    'neutral-900': '#1A1A1A',
    'scrollbar': '#C9A1A3',
    'tab-bg': '#F9F5F5',
    # 语义色
    'success': '#2E7D32',
    'warning': '#ED6C02',
    'danger': '#C62828',
    'info': '#0288D1',
    # v2 主界面
    'v2-paper': '#F6F2EE',
    'v2-line': '#E2DCD5',
    'v2-chip': '#F1EBE5',
    'v2-track': '#ECE6E0',
    # 基础
    'white': '#FFFFFF',
}

FONTS = {
    'font-display': '40pt',     # 主标题（学校 + 班级）
    'font-h1': '24pt',          # 侧栏、主区域文字
    'font-h2': '20pt',          # 按钮、应用图标区
    'font-body': '11pt',        # 对话框正文（设置、导入、询问）
    'font-small': '10pt',       # 说明文字
    'font-table': '28pt',       # 表格内容
}


# 全局字号缩放：高分屏（4K@250%/300%）下按比例把字号降一档，
# 否则固定像素的容器装不下放大的字。由 main.py 启动时设置。
FONT_SCALE = 1.0


def set_font_scale(scale: float) -> None:
    global FONT_SCALE
    FONT_SCALE = max(0.72, min(1.0, float(scale)))


def current_font_scale() -> float:
    return FONT_SCALE


def _scaled_fonts() -> dict:
    result = {}
    for name, value in FONTS.items():
        if value.endswith('pt'):
            try:
                pt = float(value[:-2]) * FONT_SCALE
            except ValueError:
                result[name] = value
                continue
            result[name] = f'{pt:.1f}pt'
        else:
            result[name] = value
    return result


def contrast_ink(background: str) -> str:
    # 以相对亮度选择对比度更高的黑字或白字。
    try:
        channels = [int(background[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    except (ValueError, TypeError):
        return '#FFFFFF'
    linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4
              for v in channels]
    luminance = sum(c * w for c, w in zip(linear, (.2126, .7152, .0722)))
    return '#000000' if luminance > .179 else '#FFFFFF'


def accent_text() -> str:
    # 浅主题色在白底上需要进一步加深。
    base = COLORS['primary']
    return _mix(base, '#000000', .62) if contrast_ink(base) == '#000000' else COLORS['primary-deep']


def render(qss: str) -> str:
    """把 QSS 里的 @token 替换成实际值。

    未知的 @xxx 原样保留，方便发现拼错的名字。
    """
    merged = {**COLORS, **_scaled_fonts()}
    if '@ink' in qss:
        merged['ink-accent'] = accent_text()
        for suffix in ('', '-hover', '-pressed'):
            merged['ink' + suffix] = contrast_ink(COLORS['primary' + suffix])
    # 长的先替换：否则 @primary 会把 @primary-muted 变成 "#9B0D14-muted"
    for name in sorted(merged, key=len, reverse=True):
        qss = qss.replace('@' + name, merged[name])
    return qss


# ---------------------------------------------------------------- 主题色
DEFAULT_PRIMARY = '#9B0D14'


def _mix(hex_a: str, hex_b: str, ratio: float) -> str:
    """把 a 向 b 混合 ratio（0..1），返回 #RRGGBB。"""
    a = hex_a.lstrip('#')
    b = hex_b.lstrip('#')
    out = []
    for i in (0, 2, 4):
        va = int(a[i:i + 2], 16)
        vb = int(b[i:i + 2], 16)
        out.append(round(va + (vb - va) * ratio))
    return '#%02X%02X%02X' % tuple(out)


def derive_palette(base: str) -> dict:
    """由主色推导整套同色系（浅底、边框、按下态等）。"""
    return {
        'primary': base,
        'primary-hover': _mix(base, '#000000', 0.12),
        'primary-pressed': _mix(base, '#000000', 0.22),
        'primary-deep': _mix(base, '#000000', 0.42),
        'primary-soft': _mix(base, '#FFFFFF', 0.92),
        'primary-tint': _mix(base, '#FFFFFF', 0.97),
        'primary-muted': _mix(base, '#FFFFFF', 0.72),
        'scrollbar': _mix(base, '#FFFFFF', 0.62),
        'tab-bg': _mix(base, '#FFFFFF', 0.95),
    }


def set_primary(hex_color: str) -> None:
    """切换主题主色，并同步所有派生色。"""
    try:
        if not hex_color or not hex_color.startswith('#'):
            hex_color = DEFAULT_PRIMARY
        COLORS.update(derive_palette(hex_color.upper()))
    except Exception:                           # noqa: BLE001
        COLORS.update(derive_palette(DEFAULT_PRIMARY))
