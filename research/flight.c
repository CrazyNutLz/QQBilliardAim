// Advance collision-free runs only. Return BEFORE the first event so the
// original Python engine resolves the complete tick, in its normal order.
// Use double temporaries and float stores at the same points as f32().
#define F(x) ((double)(float)(x))
#define ABS(x) __builtin_fabs(x)
#define N 22
typedef struct { double x,y,vx,vy,c,d,w; } Ball;
typedef struct { double x,y,ux,uy,len; } Segment;
static const double dt=.001f, D=.093023874f, R=.093023874f/2., eps=1.e-6f;

static inline double decay(double v, double a) {
    if (ABS(v)<eps) return 0;
    if (ABS(v)<a) return -v;
    return v>0 ? -a : a;
}

static inline void advance(Ball *b) {
    double vx=b->vx, vy=b->vy, fv=F(R*.4f), a=F((2.2f/fv)*dt);
    double speed=F(__builtin_sqrt(F(vx*vx+vy*vy)));
    double ux=speed?F(vx/speed):1, uy=speed?F(vy/speed):0;
    double u=F(ux*b->c+uy*b->d), t=F(ux*b->d-uy*b->c);
    double du=decay(u,a), lat=F(F(ux*vy-uy*vx)+F(-du*fv));
    double fwd=speed?speed:vx, dv=0, dw=0;
    double target=F(-R*t);
    if (ABS(F(R*t+fwd))<eps ||
        (target<fwd && -F((t-a)*R)>fwd) ||
        (target>fwd && -F((t+a)*R)<fwd)) {
        dv=F(-dt*.095f);
        dw=F(-t-(dv+fwd)/R);
    } else if (target<fwd) {
        dw=-a; dv=F(-a*fv);
    } else if (target>fwd) {
        dw=a; dv=F(dt*2.2f);
    }
    double v=F(fwd+dv);
    u=F(u+du); t=F(t+dw);
    b->vx=F(ux*v-uy*lat); b->vy=F(uy*v+ux*lat);
    b->c=F(ux*u-uy*t); b->d=F(uy*u+ux*t);
    b->w=F(b->w+decay(b->w,F(dt*1.8f)));
    b->x=F(b->x+F(dt*F((vx+b->vx)*.5)));
    b->y=F(b->y+F(dt*F((vy+b->vy)*.5)));
}

static inline int boundary(Ball *b, const Segment *segments, double catch2) {
    double x=ABS(b->x), y=ABS(b->y);
    if (x<1.57 && y<.77) return 0;
    double px=x<.8?x:x-F((double)1.67f+.003672f), py=y-F((double).87f+.003672f);
    // Negative threshold enables the additional pocket mouth checks.
    // Conservative margins ensure Python makes the actual capture decision.
    if (px*px+py*py<ABS(catch2) &&
        (catch2>0 || (x<.8 ? (ABS(px)<.044 && ABS(py)<.038) :
                               ABS(px)+ABS(py)<.101))) return 1;
    const Segment *s=segments+7*((b->x<0)*2+(b->y<0));
    for(int k=0;k<7;k++,s++) {
        double dx=F(b->x-s->x), dy=F(b->y-s->y);
        double perp=F(s->ux*dy-s->uy*dx);
        if (ABS(perp)>=R) continue;
        double along=F(s->ux*dx+s->uy*dy);
        if (along>=0 && along<s->len) return 1;
    }
    return 0;
}

// Two alternating state buffers keep rollback independent of ball count.
__declspec(dllexport) int flight(Ball *states, const Segment *segments, unsigned live,
        unsigned awake,int limit,int interval,double catch2,double *samples) {
    int ids[N], count=0;
    for(int i=0;i<N;i++) if (awake & (1u<<i)) ids[count++]=i;
    for(int n=0;n<limit;n++) {
        Ball *src=states+(n&1)*N, *dst=states+(!(n&1))*N;
        int running=0;
        for(int k=0;k<count;k++) {
            int i=ids[k];
            Ball *b=dst+i;
            *b=src[i];
            if (b->vx||b->vy||b->c||b->d||b->w) advance(b);
            if (boundary(b,segments,catch2)) return n;
            running |= ABS(b->vx)>=.01f || ABS(b->vy)>=.01f;
            for(unsigned bits=live & ~(1u<<i);bits;bits&=bits-1) {
                int j=__builtin_ctz(bits);
                Ball *other=(j<i?dst:src)+j;
                double dx=F(other->x-b->x);
                if (ABS(dx)>D) continue;
                double dy=F(other->y-b->y);
                if (F(dx*dx+dy*dy)<F(D*D) &&
                    (b->vx!=other->vx || b->vy!=other->vy)) return n;
            }
        }
        if (!running) return n;
        if ((n+1)%interval==0) {
            for(int k=0;k<count;k++) {
                int i=ids[k];
                samples[2*i]=dst[i].x; samples[2*i+1]=dst[i].y;
            }
            samples+=2*N;
        }
    }
    return limit;
}
