-- 多条班级消息：标题 / 内容 / 发布者 / 发布时间
CREATE TABLE messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    title      TEXT    NOT NULL DEFAULT '',
    body       TEXT    NOT NULL DEFAULT '',
    author     TEXT    NOT NULL DEFAULT '',
    created_at TEXT    NOT NULL,          -- YYYY-MM-DD HH:MM:SS
    updated_at TEXT    NOT NULL
);

CREATE INDEX idx_messages_created ON messages (created_at DESC, id DESC);
