// SPDX-License-Identifier: GPL-3.0-only
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "../monitor/phones_mix.h"

int main(void) {
    enum { N = 512 };
    Frame main_out[N], send[N], phones[N], a[N], b[N];
    PhonesMix mix = {0};
    for (int i = 0; i < N; ++i) {
        main_out[i] = (Frame){1.0f, 0.0f};
        send[i] = (Frame){-1.0f, 0.25f};
    }
    memcpy(a, main_out, sizeof a);
    memcpy(b, send, sizeof b);
    phones_process(&mix, main_out, send, phones, N, true);
    assert(!memcmp(phones, main_out, sizeof phones));
    phones_set(&mix, true, 0, 44100);
    for (int i = 0; i < N; i += 32)
        phones_process(&mix, main_out+i, send+i, phones+i, 32, true);
    assert(phones[0].left > 0.99f && phones[N-1].left==0 && phones[N-1].right==-0.5f);
    for (int i = 1; i < N; ++i)
        assert(fabsf(phones[i].left-phones[i-1].left) < 0.006f);
    phones_process(&mix, main_out, send, phones, N, false);
    assert(phones[0].right == 0.125f);
    phones_set(&mix, true, -6.0f, 48000);
    phones_process(&mix, main_out, send, phones, N, true);
    assert(fabsf(phones[N-1].right + 0.3338606f)<0.00001f);
    phones_set(&mix, false, 0, 44100);
    phones_process(&mix, main_out, send, phones, N, true);
    assert(!memcmp(phones+256,main_out+256,256*sizeof(Frame)));
    assert(!memcmp(main_out,a,sizeof a) && !memcmp(send,b,sizeof b));
    for(int level=-70; level<=10; ++level){
        phones_set(&mix,true,(float)level,44100);
        for(int i=0;i<N;i++){
            main_out[i] = (Frame){sinf(i*0.31f), cosf(i*0.13f)};
            send[i] = (Frame){cosf(i*0.11f), sinf(i*0.15f)};
        }
        phones_process(&mix, main_out, send, phones, N, level%2==0);
        for(int i=0;i<N;i++)
            assert(fabsf(phones[i].left)<=1.000001f && fabsf(phones[i].right)<=1.000001f);
    }
    puts("Phones Mix reference passed. This test has no hardware I/O.");
}
