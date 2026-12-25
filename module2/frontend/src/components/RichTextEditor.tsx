import { useEditor, EditorContent } from '@tiptap/react';
import StarterKit from '@tiptap/starter-kit';
import Underline from '@tiptap/extension-underline';
import { TextStyle } from '@tiptap/extension-text-style';
import { Color } from '@tiptap/extension-color';
import Highlight from '@tiptap/extension-highlight';
import { TextAlign } from '@tiptap/extension-text-align';
import { useEffect, useState, useMemo } from 'react';

interface RichTextEditorProps {
  /** 当前内容（HTML 或纯文本） */
  content: string;
  /** 内容变化回调 */
  onChange: (content: string) => void;
  /** 失去焦点回调 */
  onBlur?: () => void;
  /** 占位符 */
  placeholder?: string;
}

export const RichTextEditor = ({
  content,
  onChange,
  onBlur,
  placeholder = '在此记录你的想法...',
}: RichTextEditorProps) => {
  // 用于触发工具栏按钮状态更新的计数器
  const [toolbarRefresh, setToolbarRefresh] = useState(0);

  const editor = useEditor({
    extensions: [
      StarterKit.configure({
        heading: false,
        codeBlock: false,
        blockquote: false,
        horizontalRule: false,
      }),
      Underline,
      TextStyle,
      Color,
      Highlight.configure({ multicolor: true }),
      TextAlign.configure({ types: ['heading', 'paragraph'] }),
    ],
    content: content || '',
    onUpdate: ({ editor }) => {
      onChange(editor.getHTML());
    },
    onTransaction: () => {
      // 任何事务（格式变化、选区变化等）都触发工具栏更新
      setToolbarRefresh(k => k + 1);
    },
    onBlur: () => {
      onBlur?.();
    },
    editorProps: {
      attributes: {
        class: 'rte-content',
        'data-placeholder': placeholder,
      },
    },
  });

  // 外部内容变化时更新编辑器
  useEffect(() => {
    if (editor && content !== editor.getHTML()) {
      editor.commands.setContent(content || '');
    }
  }, [content, editor]);

  // 工具栏按钮 - 使用 mousedown 阻止默认行为，避免编辑器失去焦点
  const ToolbarButton = ({
    onClick,
    isActive,
    title,
    children,
  }: {
    onClick: () => void;
    isActive?: boolean;
    title: string;
    children: React.ReactNode;
  }) => (
    <button
      type="button"
      onMouseDown={(e) => {
        e.preventDefault();
        onClick();
      }}
      title={title}
      className={`rte-btn ${isActive ? 'rte-btn--active' : ''}`}
    >
      {children}
    </button>
  );

  const ToolbarDivider = () => <span className="rte-divider" />;

  // 格式状态需要依赖 toolbarRefresh，确保选区变化时重新计算
  const formatStates = useMemo(() => {
    if (!editor) {
      return {
        hasBold: false,
        hasItalic: false,
        hasUnderline: false,
        hasStrike: false,
        isBulletList: false,
        isOrderedList: false,
        highlightColor: undefined as string | undefined,
        textColor: undefined as string | undefined,
      };
    }
    return {
      hasBold: editor.isActive('bold'),
      hasItalic: editor.isActive('italic'),
      hasUnderline: editor.isActive('underline'),
      hasStrike: editor.isActive('strike'),
      isBulletList: editor.isActive('bulletList'),
      isOrderedList: editor.isActive('orderedList'),
      highlightColor: editor.getAttributes('highlight')?.color,
      textColor: editor.getAttributes('textStyle')?.color,
    };
  }, [editor, toolbarRefresh]);

  // 解构以方便使用
  const {
    hasBold,
    hasItalic,
    hasUnderline,
    hasStrike,
    isBulletList,
    isOrderedList,
    highlightColor,
    textColor,
  } = formatStates;

  if (!editor) {
    return null;
  }

  return (
    <div className="rte-wrapper">
      {/* 工具栏 */}
      <div className="rte-toolbar">
        <ToolbarButton
          onClick={() => editor.chain().focus().toggleBold().run()}
          isActive={hasBold}
          title="加粗 (Ctrl+B)"
        >
          <strong>B</strong>
        </ToolbarButton>
        <ToolbarButton
          onClick={() => editor.chain().focus().toggleItalic().run()}
          isActive={hasItalic}
          title="斜体 (Ctrl+I)"
        >
          <em>I</em>
        </ToolbarButton>
        <ToolbarButton
          onClick={() => editor.chain().focus().toggleUnderline().run()}
          isActive={hasUnderline}
          title="下划线 (Ctrl+U)"
        >
          <span style={{ textDecoration: 'underline' }}>U</span>
        </ToolbarButton>
        <ToolbarButton
          onClick={() => editor.chain().focus().toggleStrike().run()}
          isActive={hasStrike}
          title="删除线"
        >
          <span style={{ textDecoration: 'line-through' }}>S</span>
        </ToolbarButton>

        <ToolbarDivider />

        {/* 高亮颜色 */}
        <div className="rte-color-group">
          <span className="rte-label">高亮:</span>
          <button
            type="button"
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => editor.chain().focus().toggleHighlight({ color: '#fef08a' }).run()}
            className={`rte-color-btn ${highlightColor === '#fef08a' ? 'rte-color-btn--active' : ''}`}
            style={{ backgroundColor: '#fef08a' }}
            title="黄色高亮"
          />
          <button
            type="button"
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => editor.chain().focus().toggleHighlight({ color: '#bbf7d0' }).run()}
            className={`rte-color-btn ${highlightColor === '#bbf7d0' ? 'rte-color-btn--active' : ''}`}
            style={{ backgroundColor: '#bbf7d0' }}
            title="绿色高亮"
          />
          <button
            type="button"
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => editor.chain().focus().toggleHighlight({ color: '#fbcfe8' }).run()}
            className={`rte-color-btn ${highlightColor === '#fbcfe8' ? 'rte-color-btn--active' : ''}`}
            style={{ backgroundColor: '#fbcfe8' }}
            title="粉色高亮"
          />
          <button
            type="button"
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => editor.chain().focus().toggleHighlight({ color: '#bfdbfe' }).run()}
            className={`rte-color-btn ${highlightColor === '#bfdbfe' ? 'rte-color-btn--active' : ''}`}
            style={{ backgroundColor: '#bfdbfe' }}
            title="蓝色高亮"
          />
          <button
            type="button"
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => editor.chain().focus().unsetHighlight().run()}
            className={`rte-color-btn rte-color-btn--clear ${highlightColor ? 'rte-color-btn--active' : ''}`}
            title="清除高亮"
          >
            ✕
          </button>
        </div>

        <ToolbarDivider />

        {/* 文字颜色 */}
        <div className="rte-color-group">
          <span className="rte-label">颜色:</span>
          <button
            type="button"
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => editor.chain().focus().setColor('#ef4444').run()}
            className={`rte-color-btn ${textColor === '#ef4444' ? 'rte-color-btn--active' : ''}`}
            style={{ backgroundColor: '#ef4444' }}
            title="红色"
          />
          <button
            type="button"
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => editor.chain().focus().setColor('#f97316').run()}
            className={`rte-color-btn ${textColor === '#f97316' ? 'rte-color-btn--active' : ''}`}
            style={{ backgroundColor: '#f97316' }}
            title="橙色"
          />
          <button
            type="button"
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => editor.chain().focus().setColor('#22c55e').run()}
            className={`rte-color-btn ${textColor === '#22c55e' ? 'rte-color-btn--active' : ''}`}
            style={{ backgroundColor: '#22c55e' }}
            title="绿色"
          />
          <button
            type="button"
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => editor.chain().focus().setColor('#3b82f6').run()}
            className={`rte-color-btn ${textColor === '#3b82f6' ? 'rte-color-btn--active' : ''}`}
            style={{ backgroundColor: '#3b82f6' }}
            title="蓝色"
          />
          <button
            type="button"
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => editor.chain().focus().setColor('#6b7280').run()}
            className={`rte-color-btn ${textColor === '#6b7280' ? 'rte-color-btn--active' : ''}`}
            style={{ backgroundColor: '#6b7280' }}
            title="灰色"
          />
          <button
            type="button"
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => editor.chain().focus().unsetColor().run()}
            className={`rte-color-btn rte-color-btn--clear ${textColor ? 'rte-color-btn--active' : ''}`}
            title="清除颜色"
          >
            ✕
          </button>
        </div>

        <ToolbarDivider />

        <ToolbarButton
          onClick={() => editor.chain().focus().toggleBulletList().run()}
          isActive={isBulletList}
          title="无序列表"
        >
          •≡
        </ToolbarButton>
        <ToolbarButton
          onClick={() => editor.chain().focus().toggleOrderedList().run()}
          isActive={isOrderedList}
          title="有序列表"
        >
          1.
        </ToolbarButton>

        <ToolbarDivider />

        <ToolbarButton
          onClick={() => editor.chain().focus().undo().run()}
          isActive={false}
          title="撤销 (Ctrl+Z)"
        >
          ↩
        </ToolbarButton>
        <ToolbarButton
          onClick={() => editor.chain().focus().redo().run()}
          isActive={false}
          title="重做 (Ctrl+Y)"
        >
          ↪
        </ToolbarButton>
      </div>

      {/* 编辑区域 */}
      <EditorContent editor={editor} className="rte-editor" />
    </div>
  );
};
