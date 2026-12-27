import {createElement,
  PanelLeft, PanelLeftClose, PanelLeftOpen, Menu, SquarePen, Plus,
  Search, LibraryBig, Library, Folder, FolderOpen, Settings,
  Settings2, SlidersHorizontal, Ellipsis, EllipsisVertical, ChevronDown, ChevronUp,
  ChevronRight, ChevronLeft, ChevronsUpDown, Check, CheckCheck, ArrowUp,
  ArrowDown, ArrowRight, ArrowUpRight, MessageCircle, MessagesSquare, MessageSquare,
  MessageSquareText, Telescope, Microscope, BookOpen, BookOpenText, FileSearch,
  FileText, File, Files, FileUp, Paperclip, Upload,
  ChartNoAxesCombined, ChartColumn, Table2, Database, FlaskConical, Lightbulb,
  Sparkles, Brain, BrainCircuit, Atom, Network, ScanSearch,
  ScrollText, CircleHelp, CircleAlert, CircleCheck, CircleUserRound, Circle,
  LoaderCircle, Clock, History, Download, Share, Copy,
  RefreshCw, RotateCcw, X, Pencil, Trash2, Pin,
  PinOff, Bookmark, ListChecks, ListTodo, PanelsTopLeft, PanelRight,
  PanelRightOpen, ExternalLink, Link, TriangleAlert, Bot, Globe,
  Zap, Play, Square, StopCircle, Sun, Moon,
  Monitor, Info, Feather, BookMarked, TextSearch, Inbox,
  Send, WandSparkles, PanelTop, Archive, FolderPlus, FileSpreadsheet,
  Image, Laptop, MousePointer2, Logs, Quote, LayoutGrid,
  List, BadgeCheck, AlignLeft, Crosshair, Target, GripVertical,
  PackageOpen,
} from 'lucide';
import {Marked} from 'marked';
import DOMPurify from 'dompurify';

const icons = {
  PanelLeft, PanelLeftClose, PanelLeftOpen, Menu, SquarePen, Plus,
  Search, LibraryBig, Library, Folder, FolderOpen, Settings,
  Settings2, SlidersHorizontal, Ellipsis, EllipsisVertical, ChevronDown, ChevronUp,
  ChevronRight, ChevronLeft, ChevronsUpDown, Check, CheckCheck, ArrowUp,
  ArrowDown, ArrowRight, ArrowUpRight, MessageCircle, MessagesSquare, MessageSquare,
  MessageSquareText, Telescope, Microscope, BookOpen, BookOpenText, FileSearch,
  FileText, File, Files, FileUp, Paperclip, Upload,
  ChartNoAxesCombined, ChartColumn, Table2, Database, FlaskConical, Lightbulb,
  Sparkles, Brain, BrainCircuit, Atom, Network, ScanSearch,
  ScrollText, CircleHelp, CircleAlert, CircleCheck, CircleUserRound, Circle,
  LoaderCircle, Clock, History, Download, Share, Copy,
  RefreshCw, RotateCcw, X, Pencil, Trash2, Pin,
  PinOff, Bookmark, ListChecks, ListTodo, PanelsTopLeft, PanelRight,
  PanelRightOpen, ExternalLink, Link, TriangleAlert, Bot, Globe,
  Zap, Play, Square, StopCircle, Sun, Moon,
  Monitor, Info, Feather, BookMarked, TextSearch, Inbox,
  Send, WandSparkles, PanelTop, Archive, FolderPlus, FileSpreadsheet,
  Image, Laptop, MousePointer2, Logs, Quote, LayoutGrid,
  List, BadgeCheck, AlignLeft, Crosshair, Target, GripVertical,
  PackageOpen,
};

window.icons = (name, size = 18) => {
  if (!/^[a-z][a-z0-9-]*$/.test(name)) return '';
  const key = name.replace(/(^|-)(.)/g, (_, prefix, c) => c.toUpperCase());
  if (!Object.hasOwn(icons, key)) return '';
  const width = Number.isFinite(size) && size > 0 ? size : 18;
  return createElement(icons[key], {
    width, height: width, 'stroke-width': 1.8, 'aria-hidden': 'true',
    class: 'lucide lucide-' + name,
  }).outerHTML;
};

let gradientId = 0;
window.modelIcon = (name, size = 22) => {
  if (typeof name !== 'string' || !Object.hasOwn(MODEL_LOGOS, name)) return '';
  const width = Number.isFinite(size) && size > 0 ? size : 22;
  const content = name === 'minimax'
    ? MODEL_LOGOS[name].replaceAll('lobe-icons-minimax-_R_0_', 'robin-minimax-' + ++gradientId)
    : MODEL_LOGOS[name];
  return `<svg class="model-icon model-icon-${name}" aria-hidden="true" viewBox="0 0 24 24" width="${width}" height="${width}">${content}</svg>`;
};

const markdown = new Marked({
  renderer: {
    // Never create a request for a model-generated image or render embedded HTML.
    image() { return ''; },
    html() { return ''; },
  },
});

window.renderMD = (text) => {
  const raw = String(text ?? '');
  const result = document.createElement('div');
  try {
    result.append(DOMPurify.sanitize(markdown.parse(raw), {
      ALLOWED_TAGS: [
        'a', 'p', 'br', 'code', 'pre', 'blockquote', 'strong', 'em', 'del', 'hr',
        'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li',
        'table', 'thead', 'tbody', 'tr', 'th', 'td',
      ],
      ALLOWED_ATTR: ['href', 'start'],
      ALLOW_DATA_ATTR: false,
      ALLOW_ARIA_ATTR: false,
      RETURN_DOM_FRAGMENT: true,
    }));
    for (const link of result.querySelectorAll('a')) {
      const href = link.getAttribute('href');
      if (!/^https?:\/\//i.test(href) || !['http:', 'https:'].includes(link.protocol)) {
        link.replaceWith(...link.childNodes);
      } else {
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
      }
    }
  } catch {
    result.textContent = raw;
  }
  return result.innerHTML;
};
