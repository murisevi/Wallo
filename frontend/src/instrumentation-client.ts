// Next.js runs this file in the browser before hydrating the page.
import { captureBankArrival } from '@/lib/banking-state';
import { captureReload } from '@/lib/reload';

captureBankArrival();
captureReload();
