-- 临时作息：某一天单独用一份作息时间表（只影响当天，不写周模板 lesson_times）
-- 用途：「调整课表」窗口左侧的「临时作息（仅今天）」面板；第二天自动失效。
CREATE TABLE lesson_time_overrides (
    date         TEXT    NOT NULL,     -- YYYY-MM-DD
    period_index INTEGER NOT NULL CHECK (period_index >= 1),  -- 1=第一节
    start_time   TEXT    NOT NULL,     -- HH:MM
    end_time     TEXT    NOT NULL,     -- HH:MM
    PRIMARY KEY (date, period_index)
);
