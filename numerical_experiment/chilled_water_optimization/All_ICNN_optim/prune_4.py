import torch


class EquipmentPatternAnalyzer:
    def __init__(self):
        self.device_types = {
            "chiller": [1, 2],  # 对称列索引
            "freezing_pump": [1, 2],
            "cooling_pump": [1, 2],
            "cooling_tower": [0, 1, 2]
        }

        # 存储每个设备每个时间步的映射关系
        self.pattern_mappings = {}

    def get_symmetric_variants(self, pattern, symmetric_columns):
        """生成所有对称变体"""
        if isinstance(pattern, torch.Tensor):
            pattern = tuple(pattern.tolist())

        symmetric_variants = []

        if len(symmetric_columns) == 2:
            # 2列对称：生成2种排列
            pattern_list = list(pattern)
            # 原始
            symmetric_variants.append(tuple(pattern_list))
            # 交换对称列
            swapped = pattern_list.copy()
            swapped[symmetric_columns[0]], swapped[symmetric_columns[1]] = swapped[symmetric_columns[1]], swapped[
                symmetric_columns[0]]
            symmetric_variants.append(tuple(swapped))
        elif len(symmetric_columns) == 3:
            # 3列对称：生成6种排列
            pattern_list = list(pattern)
            from itertools import permutations
            for perm_indices in permutations([0, 1, 2]):
                new_pattern = [pattern_list[i] for i in perm_indices]
                symmetric_variants.append(tuple(new_pattern))

        return symmetric_variants

    def find_equivalent_pattern(self, pattern, unique_patterns, symmetric_columns):
        """找到原始方案对应的等效方案"""
        if isinstance(pattern, torch.Tensor):
            pattern = tuple(pattern.tolist())

        # 生成所有对称变体
        variants = self.get_symmetric_variants(pattern, symmetric_columns)

        # 在唯一等效方案中查找匹配
        for variant in variants:
            if variant in unique_patterns:
                return variant

        # 如果没有找到匹配，返回原始模式（理论上不应该发生）
        return pattern

    def get_time_step_patterns(self, device_tensor, time_step, device_type):
        """获取特定时间步的设备启停方案及映射关系"""
        num_devices = 3
        start_col = time_step * num_devices
        end_col = start_col + num_devices

        # 提取该时间步的所有原始方案
        original_patterns = []
        for row in device_tensor:
            pattern = row[start_col:end_col]
            original_patterns.append(tuple(pattern.tolist()))

        # 获取对称列配置
        symmetric_cols = self.device_types[device_type]

        # 去除对称重复得到唯一等效方案
        unique_patterns = []
        pattern_to_equivalent = {}  # 映射：原始方案 -> 等效方案
        seen_equivalents = set()

        for pattern in original_patterns:
            # 找到这个模式的等效代表
            equivalent_rep = None
            variants = self.get_symmetric_variants(pattern, symmetric_cols)

            for variant in variants:
                if variant in seen_equivalents:
                    equivalent_rep = variant
                    break

            if equivalent_rep is None:
                # 新的等效模式
                equivalent_rep = pattern
                unique_patterns.append(equivalent_rep)
                seen_equivalents.add(equivalent_rep)

            # 建立映射关系
            pattern_to_equivalent[pattern] = equivalent_rep

        return unique_patterns, pattern_to_equivalent, original_patterns

    def analyze_all_time_steps(self, chiller, freezing_pump, cooling_pump, cooling_tower):
        """分析所有时间步"""
        num_time_steps = 4
        results = {}

        for time_step in range(num_time_steps):
            # print(f"\n{'=' * 60}")
            # print(f"时间步 {time_step + 1} 分析结果:")
            # print(f"{'=' * 60}")

            # 获取每个设备在该时间步的方案
            chiller_patterns, chiller_mapping, chiller_original = self.get_time_step_patterns(
                chiller, time_step, "chiller")
            freezing_pump_patterns, freezing_pump_mapping, freezing_pump_original = self.get_time_step_patterns(
                freezing_pump, time_step, "freezing_pump")
            cooling_pump_patterns, cooling_pump_mapping, cooling_pump_original = self.get_time_step_patterns(
                cooling_pump, time_step, "cooling_pump")
            cooling_tower_patterns, cooling_tower_mapping, cooling_tower_original = self.get_time_step_patterns(
                cooling_tower, time_step, "cooling_tower")

            # 存储映射关系
            key = f"time_step_{time_step}"
            self.pattern_mappings[key] = {
                "chiller": chiller_mapping,
                "freezing_pump": freezing_pump_mapping,
                "cooling_pump": cooling_pump_mapping,
                "cooling_tower": cooling_tower_mapping
            }

            # # 打印结果
            # print(f"冷机方案数: {len(chiller_patterns)}")
            # print(f"冷机等效方案: {chiller_patterns}")
            #
            # print(f"冷冻泵方案数: {len(freezing_pump_patterns)}")
            # print(f"冷冻泵等效方案: {freezing_pump_patterns}")
            #
            # print(f"冷却泵方案数: {len(cooling_pump_patterns)}")
            # print(f"冷却泵等效方案: {cooling_pump_patterns}")
            #
            # print(f"冷却塔方案数: {len(cooling_tower_patterns)}")
            # print(f"冷却塔等效方案: {cooling_tower_patterns}")

            # 计算组合数
            total_combinations = len(chiller_patterns) * len(freezing_pump_patterns) * len(cooling_pump_patterns) * len(
                cooling_tower_patterns)
            # print(f"\n总组合数: {total_combinations}")

            results[time_step] = {
                "chiller": chiller_patterns,
                "freezing_pump": freezing_pump_patterns,
                "cooling_pump": cooling_pump_patterns,
                "cooling_tower": cooling_tower_patterns,
                "total_combinations": total_combinations
            }

        return results

    def find_equivalent_combination(self, chiller_seq, freezing_pump_seq, cooling_pump_seq, cooling_tower_seq):
        """找到给定原始序列对应的等效组合"""
        num_time_steps = 4
        num_devices = 3

        equivalent_combinations = []

        for time_step in range(num_time_steps):
            start_col = time_step * num_devices
            end_col = start_col + num_devices

            # 提取当前时间步的原始方案
            chiller_pattern = tuple(chiller_seq[start_col:end_col].tolist())
            freezing_pump_pattern = tuple(freezing_pump_seq[start_col:end_col].tolist())
            cooling_pump_pattern = tuple(cooling_pump_seq[start_col:end_col].tolist())
            cooling_tower_pattern = tuple(cooling_tower_seq[start_col:end_col].tolist())

            # 获取映射关系
            key = f"time_step_{time_step}"
            chiller_mapping = self.pattern_mappings[key]["chiller"]
            freezing_pump_mapping = self.pattern_mappings[key]["freezing_pump"]
            cooling_pump_mapping = self.pattern_mappings[key]["cooling_pump"]
            cooling_tower_mapping = self.pattern_mappings[key]["cooling_tower"]

            # 找到等效方案
            chiller_equivalent = chiller_mapping.get(chiller_pattern, chiller_pattern)
            freezing_pump_equivalent = freezing_pump_mapping.get(freezing_pump_pattern, freezing_pump_pattern)
            cooling_pump_equivalent = cooling_pump_mapping.get(cooling_pump_pattern, cooling_pump_pattern)
            cooling_tower_equivalent = cooling_tower_mapping.get(cooling_tower_pattern, cooling_tower_pattern)

            equivalent_combinations.append({
                "time_step": time_step + 1,
                "chiller": chiller_equivalent,
                "freezing_pump": freezing_pump_equivalent,
                "cooling_pump": cooling_pump_equivalent,
                "cooling_tower": cooling_tower_equivalent
            })

        return equivalent_combinations

    def print_mapping_examples(self, chiller, freezing_pump, cooling_pump, cooling_tower):
        """打印一些映射示例"""
        print(f"\n{'=' * 60}")
        print("原始方案到等效方案的映射示例:")
        print(f"{'=' * 60}")

        # 示例1：使用第一个原始方案
        chiller_seq = chiller[0]
        freezing_pump_seq = freezing_pump[0]
        cooling_pump_seq = cooling_pump[0]
        cooling_tower_seq = cooling_tower[0]

        print(f"\n示例1 - 第一个原始方案:")
        print(f"冷机原始: {chiller_seq.tolist()}")
        print(f"冷冻泵原始: {freezing_pump_seq.tolist()}")
        print(f"冷却泵原始: {cooling_pump_seq.tolist()}")
        print(f"冷却塔原始: {cooling_tower_seq.tolist()}")

        equivalents = self.find_equivalent_combination(chiller_seq, freezing_pump_seq, cooling_pump_seq,
                                                       cooling_tower_seq)

        for eq in equivalents:
            print(f"\n时间步 {eq['time_step']}:")
            print(f"  冷机等效: {eq['chiller']}")
            print(f"  冷冻泵等效: {eq['freezing_pump']}")
            print(f"  冷却泵等效: {eq['cooling_pump']}")
            print(f"  冷却塔等效: {eq['cooling_tower']}")


def main():
    # 定义设备张量
    chiller = torch.tensor([
        [0, 0, 1, 0, 0, 1, 0, 1, 1, 0, 1, 0],
        [0, 0, 1, 0, 0, 1, 0, 1, 1, 1, 1, 0],
        [0, 0, 1, 0, 0, 1, 1, 0, 1, 1, 0, 1],
        [0, 0, 1, 0, 0, 1, 1, 1, 1, 1, 1, 0],
        [0, 0, 1, 0, 1, 1, 0, 1, 1, 0, 0, 1],
        [0, 0, 1, 0, 1, 1, 0, 1, 1, 1, 0, 1],
        [0, 0, 1, 0, 1, 1, 1, 1, 0, 1, 1, 0],
        [0, 0, 1, 0, 1, 1, 1, 1, 1, 1, 0, 1],
        [0, 0, 1, 1, 0, 1, 1, 0, 1, 0, 0, 1],
        [0, 0, 1, 1, 0, 1, 1, 0, 1, 1, 0, 1],
        [0, 0, 1, 1, 0, 1, 1, 1, 1, 0, 1, 0],
        [0, 0, 1, 1, 0, 1, 1, 1, 1, 1, 1, 0],
        [0, 0, 1, 1, 1, 1, 1, 1, 0, 0, 1, 0],
        [0, 0, 1, 1, 1, 1, 1, 1, 0, 1, 1, 0],
        [0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 1],
        [0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 0, 1],
        [1, 0, 1, 1, 0, 1, 0, 1, 1, 0, 1, 0],
        [1, 0, 1, 1, 0, 1, 1, 0, 1, 0, 0, 1],
        [1, 0, 1, 1, 0, 1, 1, 0, 1, 1, 0, 1],
        [1, 0, 1, 1, 0, 1, 1, 1, 1, 0, 1, 0],
        [1, 0, 1, 1, 0, 1, 1, 1, 1, 1, 1, 0],
        [1, 0, 1, 1, 1, 1, 0, 1, 1, 0, 0, 1],
        [1, 0, 1, 1, 1, 1, 1, 1, 0, 0, 1, 0],
        [1, 0, 1, 1, 1, 1, 1, 1, 0, 1, 1, 0],
        [1, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 1],
        [1, 0, 1, 1, 1, 1, 1, 1, 1, 1, 0, 1]
    ])

    freezing_pump = torch.tensor([
        [0, 0, 1, 0, 0, 1, 0, 0, 1, 1, 0, 0],
        [0, 0, 1, 0, 0, 1, 1, 0, 1, 1, 0, 0],
        [0, 0, 1, 1, 0, 1, 1, 0, 1, 1, 0, 0],
        [1, 0, 0, 1, 0, 1, 1, 0, 1, 1, 0, 0]
    ])

    cooling_pump = torch.tensor([
        [0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1],
        [0, 0, 1, 0, 0, 1, 0, 0, 1, 1, 0, 0],
        [0, 0, 1, 0, 0, 1, 0, 1, 1, 0, 1, 0],
        [0, 0, 1, 0, 0, 1, 1, 0, 1, 1, 0, 0],
        [0, 0, 1, 1, 0, 1, 1, 0, 1, 0, 0, 1],
        [0, 0, 1, 1, 0, 1, 1, 0, 1, 1, 0, 0],
        [1, 0, 0, 1, 0, 1, 0, 0, 1, 0, 0, 1],
        [1, 0, 0, 1, 0, 1, 0, 1, 1, 0, 1, 0],
        [1, 0, 0, 1, 0, 1, 1, 0, 1, 0, 0, 1],
        [1, 0, 0, 1, 0, 1, 1, 0, 1, 1, 0, 0]
    ])

    cooling_tower = torch.tensor([
        [0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1],
        [0, 0, 1, 0, 0, 1, 0, 1, 1, 0, 1, 0]
    ])

    # 创建分析器
    analyzer = EquipmentPatternAnalyzer()

    # 分析所有时间步
    results = analyzer.analyze_all_time_steps(chiller, freezing_pump, cooling_pump, cooling_tower)

    # 打印映射示例
    analyzer.print_mapping_examples(chiller, freezing_pump, cooling_pump, cooling_tower)

    # 用户自定义查询
    print(f"\n{'=' * 60}")
    print("自定义查询:")
    print(f"{'=' * 60}")

    # 示例：查询特定原始序列的等效组合
    example_chiller = chiller[1]  # 第一个冷机方案
    example_freezing_pump = freezing_pump[1]  # 第一个冷冻泵方案
    example_cooling_pump = cooling_pump[1]  # 第一个冷却泵方案
    example_cooling_tower = cooling_tower[1]  # 第一个冷却塔方案

    equivalents = analyzer.find_equivalent_combination(
        example_chiller, example_freezing_pump, example_cooling_pump, example_cooling_tower
    )

    print(f"\n查询结果:")
    for eq in equivalents:
        print(
            f"时间步 {eq['time_step']}: 冷机{eq['chiller']} + 冷冻泵{eq['freezing_pump']} + 冷却泵{eq['cooling_pump']} + 冷却塔{eq['cooling_tower']}")


if __name__ == "__main__":
    main()
