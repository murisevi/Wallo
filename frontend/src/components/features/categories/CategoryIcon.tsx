import {
  ArrowDownLeft,
  Banknote,
  BookOpen,
  Car,
  CircleDot,
  CirclePlus,
  CreditCard,
  Dog,
  Gamepad2,
  Gift,
  GraduationCap,
  Heart,
  HeartPulse,
  House,
  Landmark,
  Laptop,
  Plane,
  Repeat,
  RotateCcw,
  Scissors,
  Shield,
  Shirt,
  ShoppingCart,
  Sofa,
  Tag,
  TrendingDown,
  TrendingUp,
  Users,
  Utensils,
  Wallet,
  Zap,
  type LucideIcon,
} from 'lucide-react';

/** The names that the server gives, see catalog.py. */
const ICONS: Record<string, LucideIcon> = {
  'arrow-down-left': ArrowDownLeft,
  banknote: Banknote,
  book: BookOpen,
  car: Car,
  'circle-dot': CircleDot,
  dog: Dog,
  'gamepad-2': Gamepad2,
  gift: Gift,
  'graduation-cap': GraduationCap,
  heart: Heart,
  'heart-pulse': HeartPulse,
  home: House,
  landmark: Landmark,
  laptop: Laptop,
  plane: Plane,
  'plus-circle': CirclePlus,
  repeat: Repeat,
  'rotate-ccw': RotateCcw,
  scissors: Scissors,
  shield: Shield,
  shirt: Shirt,
  'shopping-cart': ShoppingCart,
  sofa: Sofa,
  'trending-down': TrendingDown,
  'trending-up': TrendingUp,
  users: Users,
  utensils: Utensils,
  wallet: Wallet,
  zap: Zap,
};

const NO_COLOR = '#5d605f';

interface CategoryIconProps {
  /** Null for a movement without a category. */
  category: { icon: string; color?: string } | null;
  /** Of the circle, with its size. */
  className?: string;
  size?: number;
}

/** The icon of a category in a circle of its colour. It never depends on its name. */
export function CategoryIcon({
  category,
  className = 'h-9 w-9',
  size = 15,
}: CategoryIconProps) {
  // The user can write any icon for their own ones.
  const Icon = category ? (ICONS[category.icon.toLowerCase()] ?? Tag) : CreditCard;
  const color = category?.color ?? NO_COLOR;
  return (
    <span
      aria-hidden="true"
      className={`flex shrink-0 items-center justify-center rounded-full ${className}`}
      style={{ backgroundColor: category ? `${color}20` : '#f3f4f3', color }}
    >
      <Icon size={size} />
    </span>
  );
}
