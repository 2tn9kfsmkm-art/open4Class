-- 值日表：一天的人数不再固定 5 个
-- m0001 里的 CHECK (slot_index BETWEEN 0 AND 4) 把每天限制成 5 行，
-- 6 人/天生成时第 6 行会被截断。SQLite 不能直接改 CHECK，只能重建表再
-- 复制数据（旧数据原样保留，主键 / 列都不变，只是约束放宽成 slot_index >= 0）。
CREATE TABLE onduty_rebuild (
    date          TEXT NOT NULL,
    slot_index    INTEGER NOT NULL CHECK (slot_index >= 0),
    student_name  TEXT NOT NULL,
    job           TEXT NOT NULL,
    PRIMARY KEY (date, slot_index)
);

INSERT INTO onduty_rebuild (date, slot_index, student_name, job)
    SELECT date, slot_index, student_name, job FROM onduty;

DROP TABLE onduty;

ALTER TABLE onduty_rebuild RENAME TO onduty;
