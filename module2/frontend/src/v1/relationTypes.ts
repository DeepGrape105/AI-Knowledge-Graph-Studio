// Predicate text belongs to the author. These titles describe internal categories only.
export const relationTypes: Record<string,string> = {
  "OTHER": "其他",
  "IS_A": "子类 → 上位类",
  "HAS_SUBTYPE": "上位类 → 子类",
  "PART_OF": "部分 → 整体",
  "HAS_PART": "整体 → 部分",
  "CAUSES": "原因 → 结果",
  "DEPENDS_ON": "依赖方 → 依赖对象",
  "USES": "使用者 → 工具或方法",
  "APPLIED_TO": "方法 → 应用对象",
  "PRODUCES": "过程 → 产物",
  "TRANSFORMS_INTO": "原形态 → 新形态",
  "HAS_PROPERTY": "主体 → 属性",
  "INFLUENCES": "影响因素 → 受影响对象",
  "RELATED_TO": "一般关联",
  "SUPPORTS": "支持",
  "CONTRADICTS": "矛盾"
};
export function isCategoryCode(label: string) {
  const value = label.normalize('NFKC').trim();
  return Object.keys(relationTypes).some(key => key.includes('_')
    ? /^[a-z_-]+$/i.test(value) && key.replaceAll('_','') === value.toUpperCase().replace(/[_-]/g,'')
    : key === value);
}
